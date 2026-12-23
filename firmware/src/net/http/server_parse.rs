// SPDX-License-Identifier: Apache-2.0
//! Incremental parser for requests to the app HTTP server: HTTP/1.1
//! origin-form requests with a bounded head and body. Plan row N65.
//!
//! V1 has no HTTP server, so there is no V1 contract. The rules come from
//! "HTTP server" and the HTTP limits in `docs/network-design.md` and from
//! RFC 9112. Where RFC 9112 lets a server choose, this parser refuses:
//! - a bare LF as line end, and a CR without LF behind it,
//! - folded field lines (a line that starts with a space or tab),
//! - whitespace between a field name and its colon,
//! - any HTTP version but `HTTP/1.1`, so every request has a Host,
//! - a second Host, Content-Length or Transfer-Encoding line, also with the
//!   same value, and a Content-Length list such as `5, 5`,
//! - any transfer coding but one `chunked`,
//! - targets that are not origin-form, such as `*` or `http://host/`,
//! - a Host that is not an RFC 3986 reg-name, IPv4 or IPv6 literal (with
//!   checked `%XX` escapes, no zone identifier and no IPvFuture),
//! - chunk extensions outside RFC 9112 section 7.1.1 grammar, such as an empty
//!   name, a missing value after `=`, or whitespace before the CR.
//!
//! It accepts empty lines before the request line (RFC 9112 section 2.2).
//! They count towards [`MAX_HEAD`].
//!
//! # What the caller does
//!
//! 1. [`RequestParser::feed`] stops at the end of the head. At
//!    [`State::Body`] or [`State::Complete`] the head is valid and may be
//!    dispatched: method, target, Host and framing are checked. The body can
//!    still fail later; then the handler must not get a success.
//! 2. Feed the rest. Decoded body bytes go to `out`. With a full `out` the
//!    parser stops before the next data byte; chunk framing is taken anyway.
//! 3. After `Complete` the parser takes no bytes. Bytes left over belong to
//!    the next request. Call [`RequestParser::next_request`] and feed them
//!    again, if the connection stays open.
//! 4. After [`State::Failed`] close the connection, optionally after sending
//!    [`RequestError::status`]. The parser takes no more bytes, and
//!    `next_request` refuses: a malformed request never starts a second one.
//!    [`RequestParser::reset`] is only for a new connection.
//! 5. When the peer closes, call [`RequestParser::eof`]. Between requests
//!    that gives [`State::Closed`], inside one [`RequestError::Truncated`].
//!
//! Every error is decided at a fixed byte of the stream, so the result does
//! not depend on how the bytes were split into reads.

/// Head size limit: request line, field lines and the final empty line, with
/// every CRLF and any empty lines before the request line.
pub const MAX_HEAD: usize = 2048;
/// Field lines in one head, Host included.
pub const MAX_FIELDS: usize = 24;
/// Request target length in bytes.
pub const MAX_TARGET: usize = 256;
/// Body size limit, for Content-Length and for the decoded chunked body.
pub const MAX_BODY: u64 = 64 * 1024;
/// Chunk-size line with extensions, CRLF excluded.
pub const MAX_CHUNK_LINE: usize = 64;
/// Trailer section after the last chunk, every CRLF included.
pub const MAX_TRAILER: usize = 512;

/// Request methods the server accepts. Others get
/// [`RequestError::Method`].
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Method {
    Get,
    Head,
    Post,
    Put,
    Patch,
    Delete,
    Options,
}

impl Method {
    const ALL: [(Self, &'static [u8]); 7] = [
        (Self::Get, b"GET"),
        (Self::Head, b"HEAD"),
        (Self::Post, b"POST"),
        (Self::Put, b"PUT"),
        (Self::Patch, b"PATCH"),
        (Self::Delete, b"DELETE"),
        (Self::Options, b"OPTIONS"),
    ];

    /// Methods are case-sensitive.
    fn parse(token: &[u8]) -> Option<Self> {
        Self::ALL
            .iter()
            .find(|(_, name)| *name == token)
            .map(|(method, _)| *method)
    }
}

/// How the request body is delimited.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Framing {
    /// Content-Length, or no body at all (0).
    Length(u64),
    /// `Transfer-Encoding: chunked`.
    Chunked,
}

/// Why a request was refused.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum RequestError {
    /// The head passed [`MAX_HEAD`] bytes.
    HeadTooLarge,
    /// A control byte other than tab in the head, a CR without LF or an LF
    /// without CR.
    ForbiddenByte,
    /// Not `method SP target SP version`, with single spaces and a token
    /// method.
    RequestLine,
    /// A valid token that is not one of [`Method`].
    Method,
    /// Not origin-form, a forbidden byte in it, or a bad `%` escape.
    Target,
    /// Target longer than [`MAX_TARGET`].
    TargetTooLong,
    /// `HTTP/x.y` other than `HTTP/1.1`.
    Version,
    /// Folded line, no colon, a bad field name or a non-text value byte.
    FieldLine,
    /// More than [`MAX_FIELDS`] field lines.
    TooManyFields,
    /// No Host, a second one, or an invalid value.
    Host,
    /// Content-Length that is not one run of digits, or a second one.
    Length,
    /// Content-Length together with Transfer-Encoding.
    LengthWithChunked,
    /// Transfer-Encoding other than one `chunked`, or a second one.
    TransferCoding,
    /// The body would pass [`MAX_BODY`].
    BodyTooLarge,
    /// A chunk-size line without hex size or with bytes the parser refuses.
    ChunkLine,
    /// A chunk-size line longer than [`MAX_CHUNK_LINE`].
    ChunkLineTooLong,
    /// No CRLF right after the chunk data.
    ChunkDataEnd,
    /// A bad trailer line, or a trailer longer than [`MAX_TRAILER`].
    Trailer,
    /// The peer closed the connection inside a request.
    Truncated,
}

impl RequestError {
    /// The response status the server may send before it closes.
    pub const fn status(self) -> u16 {
        match self {
            Self::HeadTooLarge | Self::TooManyFields => 431,
            Self::Method | Self::TransferCoding => 501,
            Self::TargetTooLong => 414,
            Self::Version => 505,
            Self::BodyTooLarge => 413,
            _ => 400,
        }
    }
}

/// State of the parser after the bytes fed so far.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum State {
    /// The head is not complete.
    Head,
    /// The head is valid. Body bytes follow.
    Body,
    /// The request is complete, body included.
    Complete,
    /// The peer closed the connection between requests.
    Closed,
    /// The request was refused. Close the connection.
    Failed(RequestError),
}

/// Result of one [`RequestParser::feed`].
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Progress {
    /// Input bytes taken. The caller keeps the rest.
    pub consumed: usize,
    /// Decoded body bytes put at the start of `out`.
    pub written: usize,
    pub state: State,
}

/// A field line, as positions in the stored head.
#[derive(Copy, Clone)]
struct Field {
    name_at: u16,
    name_len: u16,
    value_at: u16,
    value_len: u16,
}

impl Field {
    const EMPTY: Self = Self {
        name_at: 0,
        name_len: 0,
        value_at: 0,
        value_len: 0,
    };
}

/// Fields that frame the request, as far as the head has gone.
struct Known {
    /// Index of the Host field line.
    host: Option<u8>,
    length: Option<u64>,
    chunked: bool,
    /// A Connection field lists `close`.
    close: bool,
}

impl Known {
    const EMPTY: Self = Self {
        host: None,
        length: None,
        chunked: false,
        close: false,
    };

    /// Checks the fields that frame the request, at their line.
    fn check(&mut self, name: &[u8], value: &[u8], index: u8) -> Result<(), RequestError> {
        if name.eq_ignore_ascii_case(b"host") {
            if self.host.is_some() || !is_host(value) {
                return Err(RequestError::Host);
            }
            self.host = Some(index);
        } else if name.eq_ignore_ascii_case(b"content-length") {
            if self.length.is_some() || value.is_empty() || !value.iter().all(u8::is_ascii_digit) {
                return Err(RequestError::Length);
            }
            if self.chunked {
                return Err(RequestError::LengthWithChunked);
            }
            let length = value.iter().fold(0u64, |sum, &digit| {
                (sum * 10 + u64::from(digit - b'0')).min(MAX_BODY + 1)
            });
            if length > MAX_BODY {
                return Err(RequestError::BodyTooLarge);
            }
            self.length = Some(length);
        } else if name.eq_ignore_ascii_case(b"transfer-encoding") {
            if self.chunked || !value.eq_ignore_ascii_case(b"chunked") {
                return Err(RequestError::TransferCoding);
            }
            if self.length.is_some() {
                return Err(RequestError::LengthWithChunked);
            }
            self.chunked = true;
        } else if name.eq_ignore_ascii_case(b"connection") {
            self.close |= value
                .split(|&b| b == b',')
                .any(|token| trim(token).eq_ignore_ascii_case(b"close"));
        }
        Ok(())
    }
}

/// Where the next body byte belongs.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Phase {
    /// Content-Length data. `left` bytes follow.
    Length,
    /// Hex digits of a chunk size.
    Size,
    /// Spaces or tabs after the size or an extension value. Only `;` may
    /// follow.
    SizeSpace,
    /// After `;`, spaces or tabs before the extension name.
    ExtSpace,
    /// Extension name, a token.
    ExtName,
    /// Spaces or tabs after the name. `=` or `;` must follow.
    NameSpace,
    /// After `=`, spaces or tabs before the value.
    ValueSpace,
    /// Token value.
    ValueToken,
    /// Inside a quoted-string value.
    Quoted,
    /// After a backslash in a quoted string.
    QuotedPair,
    /// After the closing quote.
    ValueEnd,
    /// The LF that ends a chunk-size line.
    SizeLf,
    /// Chunk data. `left` bytes follow.
    Data,
    DataCr,
    DataLf,
    /// Field name of a trailer line, or the empty line that ends it.
    TrailerName,
    /// Value of a trailer line.
    TrailerValue,
    /// The LF that ends a trailer line.
    TrailerLf,
}

/// The parser and the head it stores. Keep it in fixed storage.
pub struct RequestParser {
    state: State,
    /// Bytes of the head stored so far.
    len: usize,
    /// Start of the line being read.
    line_at: usize,
    /// The request line has been read.
    started: bool,
    method: Method,
    target_at: u16,
    target_len: u16,
    fields: [Field; MAX_FIELDS],
    count: usize,
    known: Known,
    head_ok: bool,
    framing: Framing,
    phase: Phase,
    /// Data bytes to come, of the body or of the chunk.
    left: u64,
    /// Chunk size read so far. Stops growing above [`MAX_BODY`].
    size: u64,
    /// Bytes of the current chunk-size line, or of the trailer so far.
    meta: usize,
    /// The trailer line read so far is empty.
    line_empty: bool,
    received: u64,
    buf: [u8; MAX_HEAD],
}

impl Default for RequestParser {
    fn default() -> Self {
        Self::new()
    }
}

impl RequestParser {
    pub const fn new() -> Self {
        Self {
            state: State::Head,
            len: 0,
            line_at: 0,
            started: false,
            method: Method::Get,
            target_at: 0,
            target_len: 0,
            fields: [Field::EMPTY; MAX_FIELDS],
            count: 0,
            known: Known::EMPTY,
            head_ok: false,
            framing: Framing::Length(0),
            phase: Phase::Length,
            left: 0,
            size: 0,
            meta: 0,
            line_empty: false,
            received: 0,
            buf: [0; MAX_HEAD],
        }
    }

    /// `new` in place, with every byte of the old connection erased. A whole
    /// parser is 2.4 KB, too much for a frame on core 0's stack.
    pub fn renew(&mut self) {
        self.reset();
        self.fields.fill(Field::EMPTY);
        self.buf.fill(0);
    }

    #[cfg(test)]
    pub(super) fn is_like_new(&self) -> bool {
        self.state == State::Head
            && (self.len, self.line_at, self.count, self.meta) == (0, 0, 0, 0)
            && (self.target_at, self.target_len) == (0, 0)
            && (self.left, self.size, self.received) == (0, 0, 0)
            && !(self.started || self.head_ok || self.line_empty)
            && !(self.known.chunked || self.known.close)
            && self.known.host.is_none()
            && self.known.length.is_none()
            && self.method == Method::Get
            && self.framing == Framing::Length(0)
            && self.phase == Phase::Length
            && self.buf.iter().all(|&byte| byte == 0)
            && self
                .fields
                .iter()
                .all(|f| (f.name_at, f.name_len) == (0, 0) && (f.value_at, f.value_len) == (0, 0))
    }

    /// A refused parser of zero bytes, for storage that nobody reads before
    /// `renew`. A static that holds it is .bss and not .data.
    pub(super) const VACANT: Self = {
        let mut parser = Self::new();
        parser.state = State::Failed(RequestError::HeadTooLarge);
        parser
    };

    /// Starts over for a new connection, whatever the state.
    pub fn reset(&mut self) {
        self.state = State::Head;
        self.len = 0;
        self.line_at = 0;
        self.started = false;
        self.method = Method::Get;
        self.target_at = 0;
        self.target_len = 0;
        self.count = 0;
        self.known = Known::EMPTY;
        self.head_ok = false;
        self.framing = Framing::Length(0);
        self.phase = Phase::Length;
        self.left = 0;
        self.size = 0;
        self.meta = 0;
        self.line_empty = false;
        self.received = 0;
    }

    /// Starts the next request on the same connection. Only after
    /// [`State::Complete`]; otherwise it changes nothing and returns false.
    pub fn next_request(&mut self) -> bool {
        if self.state != State::Complete {
            return false;
        }
        self.reset();
        true
    }

    /// Takes received bytes. In the head it stops right after the head, so
    /// the caller can look at it before the body. In the body it stops when
    /// `out` is full and a data byte is next, or at the end of the request.
    /// When the state is not `Head` or `Body` it takes nothing.
    pub fn feed(&mut self, input: &[u8], out: &mut [u8]) -> Progress {
        let mut consumed = 0;
        let mut written = 0;
        if self.state == State::Head {
            consumed = self.feed_head(input);
            // Stop at the end of the head, also when body bytes follow, so
            // the caller can dispatch the head first.
            return self.progress(consumed, 0);
        }
        while self.state == State::Body {
            let rest = input.get(consumed..).unwrap_or_default();
            let room = out.get_mut(written..).unwrap_or_default();
            let Some(&byte) = rest.first() else { break };
            if matches!(self.phase, Phase::Length | Phase::Data) {
                if room.is_empty() {
                    break;
                }
                let count = rest.len().min(room.len()).min(at_most(self.left));
                if let (Some(to), Some(from)) = (room.get_mut(..count), rest.get(..count)) {
                    to.copy_from_slice(from);
                }
                consumed += count;
                written += count;
                self.data(count as u64);
            } else {
                consumed += 1;
                self.chunk_byte(byte);
            }
        }
        self.progress(consumed, written)
    }

    /// The peer closed the connection.
    pub fn eof(&mut self) -> State {
        match self.state {
            State::Head if !self.started && self.line_at == self.len => self.state = State::Closed,
            State::Head | State::Body => self.state = State::Failed(RequestError::Truncated),
            _ => {}
        }
        self.state
    }

    pub fn state(&self) -> State {
        self.state
    }

    /// Body bytes delivered so far, without chunk framing.
    pub fn received(&self) -> u64 {
        self.received
    }

    /// The method, valid once the head is complete.
    pub fn method(&self) -> Option<Method> {
        self.head_done().then_some(self.method)
    }

    /// The request target, path and query, as sent.
    pub fn target(&self) -> Option<&[u8]> {
        if !self.head_done() {
            return None;
        }
        let at = usize::from(self.target_at);
        self.buf.get(at..at + usize::from(self.target_len))
    }

    /// The target up to the first `?`.
    pub fn path(&self) -> Option<&[u8]> {
        let target = self.target()?;
        let end = target.iter().position(|&b| b == b'?');
        target.get(..end.unwrap_or(target.len()))
    }

    /// The target after the first `?`, if there is one.
    pub fn query(&self) -> Option<&[u8]> {
        let target = self.target()?;
        let at = target.iter().position(|&b| b == b'?')?;
        target.get(at + 1..)
    }

    /// The Host value.
    pub fn host(&self) -> Option<&[u8]> {
        let index = usize::from(self.known.host?);
        self.head_done()
            .then(|| self.value(self.fields.get(index)?))
            .flatten()
    }

    pub fn framing(&self) -> Option<Framing> {
        self.head_done().then_some(self.framing)
    }

    /// A Connection field lists `close`.
    pub fn wants_close(&self) -> bool {
        self.head_done() && self.known.close
    }

    /// Field lines in the head.
    pub fn field_count(&self) -> usize {
        if self.head_done() { self.count } else { 0 }
    }

    /// The value of the first field line with this name, the case of `name`
    /// ignored. Spaces and tabs around the value are removed.
    pub fn header(&self, name: &[u8]) -> Option<&[u8]> {
        self.header_at(self.field_index(name)?)
    }

    /// Name and value of field line `index`, in arrival order.
    pub fn field(&self, index: usize) -> Option<(&[u8], &[u8])> {
        if index >= self.field_count() {
            return None;
        }
        let field = self.fields.get(index)?;
        Some((self.name(field)?, self.value(field)?))
    }

    fn header_at(&self, index: usize) -> Option<&[u8]> {
        self.field(index).map(|(_, value)| value)
    }

    fn field_index(&self, name: &[u8]) -> Option<usize> {
        (0..self.field_count()).find(|&index| {
            self.field(index)
                .is_some_and(|(found, _)| found.eq_ignore_ascii_case(name))
        })
    }

    /// The head was valid. A later body failure keeps it readable.
    fn head_done(&self) -> bool {
        self.head_ok
    }

    fn name(&self, field: &Field) -> Option<&[u8]> {
        let at = usize::from(field.name_at);
        self.buf.get(at..at + usize::from(field.name_len))
    }

    fn value(&self, field: &Field) -> Option<&[u8]> {
        let at = usize::from(field.value_at);
        self.buf.get(at..at + usize::from(field.value_len))
    }

    fn progress(&self, consumed: usize, written: usize) -> Progress {
        Progress {
            consumed,
            written,
            state: self.state,
        }
    }

    fn fail(&mut self, error: RequestError) {
        self.state = State::Failed(error);
    }

    /// Stores head bytes and judges each line at its LF.
    fn feed_head(&mut self, input: &[u8]) -> usize {
        let mut taken = 0;
        for &byte in input {
            if self.state != State::Head {
                break;
            }
            taken += 1;
            let after_cr = self.len > self.line_at && self.byte(self.len - 1) == b'\r';
            let Some(slot) = self.buf.get_mut(self.len) else {
                self.fail(RequestError::HeadTooLarge);
                break;
            };
            *slot = byte;
            self.len += 1;
            if after_cr != (byte == b'\n') || is_control(byte) {
                self.fail(RequestError::ForbiddenByte);
            } else if byte == b'\n' {
                if let Err(error) = self.end_line() {
                    self.fail(error);
                }
            }
        }
        taken
    }

    fn byte(&self, at: usize) -> u8 {
        self.buf.get(at).copied().unwrap_or(0)
    }

    fn end_line(&mut self) -> Result<(), RequestError> {
        let at = self.line_at;
        let end = self.len - 2;
        self.line_at = self.len;
        if !self.started {
            if at == end {
                return Ok(());
            }
            self.started = true;
            return self.request_line(at, end);
        }
        if at == end {
            return self.end_head();
        }
        self.field_line(at, end)
    }

    fn request_line(&mut self, at: usize, end: usize) -> Result<(), RequestError> {
        let line = self.buf.get(at..end).unwrap_or_default();
        let mut parts = line.split(|&b| b == b' ');
        let (Some(method), Some(target), Some(version), None) =
            (parts.next(), parts.next(), parts.next(), parts.next())
        else {
            return Err(RequestError::RequestLine);
        };
        if method.is_empty() || !method.iter().all(|&b| is_token(b)) {
            return Err(RequestError::RequestLine);
        }
        if version != b"HTTP/1.1" {
            return Err(match version {
                [b'H', b'T', b'T', b'P', b'/', major, b'.', minor]
                    if major.is_ascii_digit() && minor.is_ascii_digit() =>
                {
                    RequestError::Version
                }
                _ => RequestError::RequestLine,
            });
        }
        self.method = Method::parse(method).ok_or(RequestError::Method)?;
        if target.is_empty() {
            return Err(RequestError::RequestLine);
        }
        if target.len() > MAX_TARGET {
            return Err(RequestError::TargetTooLong);
        }
        if !is_origin_form(target) {
            return Err(RequestError::Target);
        }
        self.target_at = (at + method.len() + 1) as u16;
        self.target_len = target.len() as u16;
        Ok(())
    }

    fn field_line(&mut self, at: usize, end: usize) -> Result<(), RequestError> {
        let line = self.buf.get(at..end).unwrap_or_default();
        let colon = line.iter().position(|&b| b == b':');
        let Some(colon) = colon.filter(|&colon| colon > 0) else {
            return Err(RequestError::FieldLine);
        };
        let (name, value) = line.split_at(colon);
        let value = value.get(1..).unwrap_or_default();
        if !name.iter().all(|&b| is_token(b)) || value.iter().any(|&b| is_control(b)) {
            return Err(RequestError::FieldLine);
        }
        if self.count == MAX_FIELDS {
            return Err(RequestError::TooManyFields);
        }
        let start = value.iter().position(|&b| !is_space(b)).unwrap_or(0);
        let stop = value
            .iter()
            .rposition(|&b| !is_space(b))
            .map_or(0, |i| i + 1);
        let value = value.get(start..stop).unwrap_or_default();
        let field = Field {
            name_at: at as u16,
            name_len: colon as u16,
            value_at: (at + colon + 1 + start) as u16,
            value_len: value.len() as u16,
        };
        let index = self.count;
        if let Some(slot) = self.fields.get_mut(index) {
            *slot = field;
        }
        self.count += 1;
        self.known.check(name, value, index as u8)
    }

    fn end_head(&mut self) -> Result<(), RequestError> {
        if self.known.host.is_none() {
            return Err(RequestError::Host);
        }
        self.head_ok = true;
        if self.known.chunked {
            self.framing = Framing::Chunked;
            self.phase = Phase::Size;
            self.state = State::Body;
        } else {
            let length = self.known.length.unwrap_or(0);
            self.framing = Framing::Length(length);
            self.phase = Phase::Length;
            self.left = length;
            self.state = if length == 0 {
                State::Complete
            } else {
                State::Body
            };
        }
        Ok(())
    }

    /// `count` data bytes were delivered.
    fn data(&mut self, count: u64) {
        self.received += count;
        self.left -= count;
        if self.left == 0 {
            if self.phase == Phase::Length {
                self.state = State::Complete;
            } else {
                self.phase = Phase::DataCr;
            }
        }
    }

    fn chunk_byte(&mut self, byte: u8) {
        if let Err(error) = self.chunk_step(byte) {
            self.fail(error);
        }
    }

    fn chunk_step(&mut self, byte: u8) -> Result<(), RequestError> {
        use RequestError::*;
        match self.phase {
            Phase::Size
            | Phase::SizeSpace
            | Phase::ExtSpace
            | Phase::ExtName
            | Phase::NameSpace
            | Phase::ValueSpace
            | Phase::ValueToken
            | Phase::Quoted
            | Phase::QuotedPair
            | Phase::ValueEnd => {
                self.meta += 1;
                if byte != b'\r' && self.meta > MAX_CHUNK_LINE {
                    return Err(ChunkLineTooLong);
                }
                self.phase = self.size_byte(byte).ok_or(ChunkLine)?;
            }
            Phase::SizeLf => {
                if byte != b'\n' {
                    return Err(ChunkLine);
                }
                self.end_size_line()?;
            }
            Phase::DataCr | Phase::DataLf => {
                let expected = if self.phase == Phase::DataCr {
                    b'\r'
                } else {
                    b'\n'
                };
                if byte != expected {
                    return Err(ChunkDataEnd);
                }
                self.phase = if byte == b'\r' {
                    Phase::DataLf
                } else {
                    Phase::Size
                };
            }
            Phase::TrailerName | Phase::TrailerValue | Phase::TrailerLf => {
                self.meta += 1;
                if self.meta > MAX_TRAILER {
                    return Err(Trailer);
                }
                self.trailer_byte(byte).ok_or(Trailer)?;
            }
            Phase::Length | Phase::Data => {}
        }
        Ok(())
    }

    /// The next phase of a chunk-size line, or `None` for a bad byte.
    ///
    /// RFC 9112 section 7.1.1: `chunk-size *( BWS ";" BWS ext-name
    /// [ BWS "=" BWS ext-val ] ) CRLF`, where `ext-val` is a token or a
    /// quoted-string. Whitespace before the CR is refused.
    fn size_byte(&mut self, byte: u8) -> Option<Phase> {
        use Phase::*;
        let digits = self.meta > 1;
        let space = is_space(byte);
        let token = is_token(byte);
        Some(match (self.phase, byte) {
            (Size, _) if byte.is_ascii_hexdigit() => {
                let digit = u64::from(char::from(byte).to_digit(16)?);
                self.size = (self.size * 16 + digit).min(MAX_BODY + 1);
                Size
            }
            (Size, _) if !digits => return None,
            (Size | ExtName | ValueToken | ValueEnd, b'\r') => SizeLf,
            (Size | SizeSpace | ValueToken | ValueEnd, _) if space => SizeSpace,
            (Size | SizeSpace | ExtName | NameSpace | ValueToken | ValueEnd, b';') => ExtSpace,
            (ExtSpace, _) if space => ExtSpace,
            (ExtSpace | ExtName, _) if token => ExtName,
            (ExtName | NameSpace, _) if space => NameSpace,
            (ExtName | NameSpace, b'=') => ValueSpace,
            (ValueSpace, _) if space => ValueSpace,
            (ValueSpace, b'"') => Quoted,
            (ValueSpace | ValueToken, _) if token => ValueToken,
            (Quoted, b'"') => ValueEnd,
            (Quoted, b'\\') => QuotedPair,
            (Quoted | QuotedPair, _) if is_line_byte(byte) => Quoted,
            _ => return None,
        })
    }

    fn end_size_line(&mut self) -> Result<(), RequestError> {
        let size = core::mem::replace(&mut self.size, 0);
        self.meta = 0;
        if self.received + size > MAX_BODY {
            return Err(RequestError::BodyTooLarge);
        }
        if size == 0 {
            self.phase = Phase::TrailerName;
            self.line_empty = true;
        } else {
            self.left = size;
            self.phase = Phase::Data;
        }
        Ok(())
    }

    /// Takes one trailer byte. `None` for a bad one.
    fn trailer_byte(&mut self, byte: u8) -> Option<()> {
        match (self.phase, byte) {
            (Phase::TrailerLf, b'\n') => {
                if self.line_empty {
                    self.state = State::Complete;
                }
                self.phase = Phase::TrailerName;
                self.line_empty = true;
            }
            (Phase::TrailerName, b'\r') if self.line_empty => self.phase = Phase::TrailerLf,
            (Phase::TrailerName, b':') if !self.line_empty => self.phase = Phase::TrailerValue,
            (Phase::TrailerName, _) if is_token(byte) => self.line_empty = false,
            (Phase::TrailerValue, b'\r') => self.phase = Phase::TrailerLf,
            (Phase::TrailerValue, _) if is_line_byte(byte) => {}
            _ => return None,
        }
        Some(())
    }
}

fn at_most(limit: u64) -> usize {
    usize::try_from(limit).unwrap_or(usize::MAX)
}

/// Control bytes other than tab. CR and LF are judged by the caller.
fn is_control(byte: u8) -> bool {
    (byte < 0x20 && byte != b'\t' && byte != b'\r' && byte != b'\n') || byte == 0x7F
}

/// A byte inside a line: text, tab or obs-text.
fn is_line_byte(byte: u8) -> bool {
    !is_control(byte) && byte != b'\r' && byte != b'\n'
}

fn is_space(byte: u8) -> bool {
    byte == b' ' || byte == b'\t'
}

fn trim(bytes: &[u8]) -> &[u8] {
    let start = bytes
        .iter()
        .position(|&b| !is_space(b))
        .unwrap_or(bytes.len());
    let stop = bytes
        .iter()
        .rposition(|&b| !is_space(b))
        .map_or(0, |i| i + 1);
    bytes.get(start..stop.max(start)).unwrap_or_default()
}

/// RFC 9110 tchar.
fn is_token(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&byte)
}

/// Starts with `/`, visible ASCII except `#`, and every `%` has two hex
/// digits behind it.
fn is_origin_form(target: &[u8]) -> bool {
    if target.first() != Some(&b'/') {
        return false;
    }
    let mut index = 0;
    while let Some(&byte) = target.get(index) {
        if !(b'!'..=b'~').contains(&byte) || byte == b'#' {
            return false;
        }
        if byte == b'%' {
            let hex = target.get(index + 1..index + 3).unwrap_or_default();
            if hex.len() != 2 || !hex.iter().all(u8::is_ascii_hexdigit) {
                return false;
            }
        }
        index += 1;
    }
    true
}

/// `uri-host [":" port]`: a registered name, IPv4 address or bracketed IPv6
/// literal, and a port of at most five digits up to 65535.
fn is_host(value: &[u8]) -> bool {
    let (host, port) = match value.first() {
        Some(b'[') => {
            let Some(close) = value.iter().position(|&b| b == b']') else {
                return false;
            };
            let (literal, rest) = value.split_at(close + 1);
            if !is_ipv6(literal.get(1..close).unwrap_or_default()) {
                return false;
            }
            match rest {
                [] => (literal, None),
                [b':', port @ ..] => (literal, Some(port)),
                _ => return false,
            }
        }
        _ => match value.iter().position(|&b| b == b':') {
            Some(colon) => {
                let (host, port) = value.split_at(colon);
                (host, port.get(1..))
            }
            None => (value, None),
        },
    };
    let name_ok = host.first() == Some(&b'[') || is_reg_name(host);
    let port_ok = port.map_or(true, |port| {
        !port.is_empty()
            && port.len() <= 5
            && port.iter().all(u8::is_ascii_digit)
            && port
                .iter()
                .fold(0u32, |sum, &d| sum * 10 + u32::from(d - b'0'))
                <= 65535
    });
    name_ok && port_ok
}

/// RFC 3986 reg-name, not empty: unreserved, sub-delims and `%` with two
/// hex digits.
fn is_reg_name(host: &[u8]) -> bool {
    let mut index = 0;
    while let Some(&byte) = host.get(index) {
        if byte == b'%' {
            let hex = host.get(index + 1..index + 3).unwrap_or_default();
            if hex.len() != 2 || !hex.iter().all(u8::is_ascii_hexdigit) {
                return false;
            }
            index += 3;
        } else if byte.is_ascii_alphanumeric() || b"-._~!$&'()*+,;=".contains(&byte) {
            index += 1;
        } else {
            return false;
        }
    }
    index > 0
}

/// RFC 3986 IPv6address: eight groups of one to four hex digits, `::` once
/// for one or more zero groups, and an optional dotted IPv4 address as the
/// last two groups. Zone identifiers and IPvFuture are refused.
fn is_ipv6(text: &[u8]) -> bool {
    let gap = text.windows(2).position(|pair| pair == b"::");
    let (head, tail) = match gap {
        Some(at) => (
            text.get(..at).unwrap_or_default(),
            text.get(at + 2..).unwrap_or_default(),
        ),
        None => (&[][..], text),
    };
    if tail.windows(2).any(|pair| pair == b"::") {
        return false;
    }
    let (Some(before), Some(after)) = (groups(head, false), groups(tail, true)) else {
        return false;
    };
    match gap {
        Some(_) => before + after <= 7,
        None => after == 8,
    }
}

/// Counts the 16-bit groups of a colon-separated part. Empty counts 0. With
/// `last`, the final piece may be a dotted IPv4 address, worth two groups.
fn groups(part: &[u8], last: bool) -> Option<usize> {
    if part.is_empty() {
        return Some(0);
    }
    let total = part.split(|&b| b == b':').count();
    let mut count = 0;
    for (index, piece) in part.split(|&b| b == b':').enumerate() {
        if last && index + 1 == total && piece.contains(&b'.') {
            if !is_ipv4(piece) {
                return None;
            }
            count += 2;
        } else if (1..=4).contains(&piece.len()) && piece.iter().all(u8::is_ascii_hexdigit) {
            count += 1;
        } else {
            return None;
        }
    }
    Some(count)
}

/// Four dec-octets from 0 to 255 without leading zeros.
fn is_ipv4(text: &[u8]) -> bool {
    let mut count = 0;
    for octet in text.split(|&b| b == b'.') {
        count += 1;
        let valid = match octet {
            [b'0'] => true,
            [b'1'..=b'9', rest @ ..] if rest.len() <= 2 => {
                rest.iter().all(u8::is_ascii_digit)
                    && octet
                        .iter()
                        .fold(0u32, |sum, &d| sum * 10 + u32::from(d - b'0'))
                        <= 255
            }
            _ => false,
        };
        if !valid {
            return false;
        }
    }
    count == 4
}

#[cfg(test)]
mod tests {
    extern crate std;
    use super::Method;
    use super::RequestError::*;
    use super::*;
    use std::vec::Vec;

    const DONE: State = State::Complete;

    fn failed(error: RequestError) -> State {
        State::Failed(error)
    }

    /// Outcome of feeding pieces: state, body, bytes taken.
    #[derive(Debug, Eq, PartialEq)]
    struct Outcome {
        state: State,
        body: Vec<u8>,
        taken: usize,
    }

    /// Feeds `pieces` in order with an `out` of `room` bytes, as a server
    /// would: each piece is offered until the parser stops taking it.
    fn run_on(parser: &mut RequestParser, pieces: &[&[u8]], room: usize) -> Outcome {
        let mut body = Vec::new();
        let mut taken = 0;
        let mut out = std::vec![0u8; room];
        for piece in pieces {
            let mut rest: &[u8] = piece;
            loop {
                let progress = parser.feed(rest, &mut out);
                body.extend_from_slice(&out[..progress.written]);
                taken += progress.consumed;
                rest = &rest[progress.consumed..];
                let moved = progress.consumed > 0 || progress.written > 0;
                if rest.is_empty() || !moved {
                    break;
                }
            }
        }
        Outcome {
            state: parser.state(),
            body,
            taken,
        }
    }

    fn run(pieces: &[&[u8]], room: usize) -> Outcome {
        run_on(&mut RequestParser::new(), pieces, room)
    }

    /// The outcome must not depend on how the request is split: whole, one
    /// byte at a time, at every single split and with small `out` sizes.
    fn check(wire: &[u8]) -> Outcome {
        let whole = run(&[wire], 4096);
        let bytes: Vec<&[u8]> = wire.chunks(1).collect();
        assert_eq!(run(&bytes, 4096), whole, "byte at a time");
        for at in 0..=wire.len() {
            let (a, b) = wire.split_at(at);
            assert_eq!(run(&[a, b], 4096), whole, "split at {at}");
        }
        for room in [1, 2, 3, 7] {
            assert_eq!(run(&[wire], room), whole, "out of {room}");
        }
        whole
    }

    fn state_of(wire: &[u8]) -> State {
        check(wire).state
    }

    fn get(fields: &str) -> Vec<u8> {
        std::format!("GET / HTTP/1.1\r\nHost: a\r\n{fields}\r\n").into_bytes()
    }

    fn post(fields: &str, body: &[u8]) -> Vec<u8> {
        let mut wire = std::format!("POST /p HTTP/1.1\r\nHost: a\r\n{fields}\r\n").into_bytes();
        wire.extend_from_slice(body);
        wire
    }

    #[test]
    fn simple_get() {
        let wire = b"GET /a/b?x=1&y HTTP/1.1\r\nHost: badge.local:8080\r\nX-A:  v w \r\n\r\n";
        let outcome = check(wire);
        assert_eq!(outcome.state, DONE);
        assert_eq!(outcome.taken, wire.len());
        let mut parser = RequestParser::new();
        run_on(&mut parser, &[wire], 16);
        assert_eq!(parser.method(), Some(Method::Get));
        assert_eq!(parser.target(), Some(&b"/a/b?x=1&y"[..]));
        assert_eq!(parser.path(), Some(&b"/a/b"[..]));
        assert_eq!(parser.query(), Some(&b"x=1&y"[..]));
        assert_eq!(parser.host(), Some(&b"badge.local:8080"[..]));
        assert_eq!(parser.header(b"x-a"), Some(&b"v w"[..]));
        assert_eq!(
            parser.field(0),
            Some((&b"Host"[..], &b"badge.local:8080"[..]))
        );
        assert_eq!(parser.field_count(), 2);
        assert_eq!(parser.framing(), Some(Framing::Length(0)));
        assert!(!parser.wants_close());
    }

    #[test]
    fn head_is_hidden_until_valid() {
        let mut parser = RequestParser::new();
        run_on(&mut parser, &[b"GET / HTTP/1.1\r\nHost: a\r\n"], 8);
        assert_eq!(parser.state(), State::Head);
        assert_eq!(parser.method(), None);
        assert_eq!(parser.host(), None);
        assert_eq!(parser.field_count(), 0);
        let mut parser = RequestParser::new();
        run_on(&mut parser, &[b"GET / HTTP/1.1\r\n\r\n"], 8);
        assert_eq!(parser.state(), failed(Host));
        assert_eq!(parser.target(), None);
    }

    #[test]
    fn every_method() {
        for (method, name) in Method::ALL {
            let wire = std::format!(
                "{} / HTTP/1.1\r\nHost: a\r\n\r\n",
                core::str::from_utf8(name).unwrap()
            );
            let mut parser = RequestParser::new();
            assert_eq!(run_on(&mut parser, &[wire.as_bytes()], 8).state, DONE);
            assert_eq!(parser.method(), Some(method));
        }
        assert_eq!(
            state_of(b"get / HTTP/1.1\r\nHost: a\r\n\r\n"),
            failed(RequestError::Method)
        );
        assert_eq!(
            state_of(b"TRACE / HTTP/1.1\r\nHost: a\r\n\r\n"),
            failed(RequestError::Method)
        );
        assert_eq!(
            state_of(b"G(T / HTTP/1.1\r\nHost: a\r\n\r\n"),
            failed(RequestLine)
        );
    }

    #[test]
    fn request_line_shape() {
        for line in [
            &b"GET /  HTTP/1.1"[..],
            b"GET  / HTTP/1.1",
            b" GET / HTTP/1.1",
            b"GET / HTTP/1.1 ",
            b"GET /",
            b"GET / HTTP/1.1 x",
            b"GET\t/ HTTP/1.1",
            b"GET / http/1.1",
            b"GET / HTTP/11",
        ] {
            let mut wire = line.to_vec();
            wire.extend_from_slice(b"\r\nHost: a\r\n\r\n");
            assert_eq!(state_of(&wire), failed(RequestLine), "{line:?}");
        }
        for version in ["HTTP/1.0", "HTTP/2.0", "HTTP/0.9"] {
            let wire = std::format!("GET / {version}\r\nHost: a\r\n\r\n");
            assert_eq!(state_of(wire.as_bytes()), failed(Version));
        }
    }

    #[test]
    fn targets() {
        for target in [
            "/",
            "/a%20b",
            "/x?y=%2F",
            "/;a=b@c:d!$&'()*+,~",
            "/a/../b",
            "/^|{}[]\"<>",
        ] {
            let wire = std::format!("GET {target} HTTP/1.1\r\nHost: a\r\n\r\n");
            assert_eq!(state_of(wire.as_bytes()), DONE, "{target}");
        }
        for target in [
            "*",
            "http://a/",
            "a",
            "/a#b",
            "/%2",
            "/%zz",
            "/%",
            "/\x7f",
            "/\u{e9}",
        ] {
            let wire = std::format!("OPTIONS {target} HTTP/1.1\r\nHost: a\r\n\r\n");
            let expected = if target == "/\x7f" {
                ForbiddenByte
            } else {
                Target
            };
            assert_eq!(state_of(wire.as_bytes()), failed(expected), "{target}");
        }
    }

    #[test]
    fn target_limit() {
        for (len, state) in [
            (MAX_TARGET - 1, DONE),
            (MAX_TARGET, DONE),
            (MAX_TARGET + 1, failed(TargetTooLong)),
        ] {
            let target = std::format!("/{}", "a".repeat(len - 1));
            let wire = std::format!("GET {target} HTTP/1.1\r\nHost: a\r\n\r\n");
            assert_eq!(run(&[wire.as_bytes()], 8).state, state, "{len}");
        }
    }

    #[test]
    fn line_ends() {
        assert_eq!(
            state_of(b"GET / HTTP/1.1\nHost: a\r\n\r\n"),
            failed(ForbiddenByte)
        );
        assert_eq!(
            state_of(b"GET / HTTP/1.1\r\nHost: a\n\r\n"),
            failed(ForbiddenByte)
        );
        assert_eq!(
            state_of(b"GET / HTTP/1.1\r\nHost: a\r\n\n"),
            failed(ForbiddenByte)
        );
        assert_eq!(
            state_of(b"GET / HTTP/1.1\r\nHost: a\rb\r\n\r\n"),
            failed(ForbiddenByte)
        );
        assert_eq!(
            state_of(b"GET / HTTP/1.1\r\r\nHost: a\r\n\r\n"),
            failed(ForbiddenByte)
        );
        assert_eq!(
            state_of(b"GET / HTTP/1.1\r\nX: \x00\r\nHost: a\r\n\r\n"),
            failed(ForbiddenByte)
        );
        assert_eq!(
            state_of(b"GET / HTTP/1.1\r\nX: a\tb\xff\r\nHost: a\r\n\r\n"),
            DONE
        );
        // The forbidden byte is found where it is, before the bad line ends.
        let outcome = check(b"XX\x01 junk\r\n");
        assert_eq!(outcome.state, failed(ForbiddenByte));
        assert_eq!(outcome.taken, 3);
    }

    #[test]
    fn empty_lines_before_request() {
        let outcome = check(b"\r\n\r\nGET / HTTP/1.1\r\nHost: a\r\n\r\n");
        assert_eq!(outcome.state, DONE);
    }

    #[test]
    fn field_lines() {
        assert_eq!(state_of(&get("X: a\r\n b\r\n")), failed(FieldLine));
        assert_eq!(state_of(&get("X: a\r\n\tb\r\n")), failed(FieldLine));
        assert_eq!(state_of(&get("X : a\r\n")), failed(FieldLine));
        assert_eq!(state_of(&get(": a\r\n")), failed(FieldLine));
        assert_eq!(state_of(&get("Xa\r\n")), failed(FieldLine));
        assert_eq!(state_of(&get("X\x7fa: b\r\n")), failed(ForbiddenByte));
        assert_eq!(state_of(&get("X\u{e9}: b\r\n")), failed(FieldLine));
        assert_eq!(state_of(&get("X:\r\nY:a:b\r\n")), DONE);
        let mut parser = RequestParser::new();
        run_on(&mut parser, &[&get("X:\r\nY: a : b\r\nY: 2\r\n")], 8);
        assert_eq!(parser.header(b"X"), Some(&b""[..]));
        assert_eq!(parser.header(b"y"), Some(&b"a : b"[..]));
        assert_eq!(parser.field(3), Some((&b"Y"[..], &b"2"[..])));
        assert_eq!(parser.header(b"z"), None);
    }

    #[test]
    fn field_limit() {
        let fields = |count: usize| {
            (1..count)
                .map(|i| std::format!("F{i}: v\r\n"))
                .collect::<std::string::String>()
        };
        assert_eq!(state_of(&get(&fields(MAX_FIELDS - 1))), DONE);
        assert_eq!(state_of(&get(&fields(MAX_FIELDS))), DONE);
        assert_eq!(
            state_of(&get(&fields(MAX_FIELDS + 1))),
            failed(TooManyFields)
        );
    }

    /// A GET head of exactly `len` bytes.
    fn head_of(len: usize) -> Vec<u8> {
        let base = get("X: \r\n").len();
        get(&std::format!("X: {}\r\n", "v".repeat(len - base)))
    }

    #[test]
    fn head_limit() {
        assert_eq!(head_of(MAX_HEAD - 1).len(), MAX_HEAD - 1);
        assert_eq!(run(&[&head_of(MAX_HEAD - 1)], 8).state, DONE);
        assert_eq!(run(&[&head_of(MAX_HEAD)], 8).state, DONE);
        let outcome = run(&[&head_of(MAX_HEAD + 1)], 8);
        assert_eq!(outcome.state, failed(HeadTooLarge));
        assert_eq!(outcome.taken, MAX_HEAD + 1);
        let endless = std::vec![b'a'; 5000];
        assert_eq!(run(&[&endless], 8).state, failed(HeadTooLarge));
        let mut lines = std::vec![];
        for _ in 0..1025 {
            lines.extend_from_slice(b"\r\n");
        }
        assert_eq!(run(&[&lines], 8).state, failed(HeadTooLarge));
    }

    #[test]
    fn host_rules() {
        for host in [
            "a",
            "a.b",
            "a:1",
            "a:65535",
            "10.0.0.1:80",
            "[::1]",
            "[fe80::1]:8080",
            "x-y_z~%41",
            "[1:2:3:4:5:6:7:8]",
            "[::]",
            "[1::]",
            "[::ffff:10.0.0.1]:1",
            "[1:2:3:4:5:6:1.2.3.4]",
            "[ABCD::0:1]",
            "a%2Fb",
            "%41",
        ] {
            assert_eq!(
                state_of(&std::format!("GET / HTTP/1.1\r\nHost: {host}\r\n\r\n").into_bytes()),
                DONE,
                "{host}"
            );
        }
        for host in [
            "",
            "a:",
            "a:65536",
            "a:123456",
            "a:1x",
            "a b",
            "a/b",
            "a@b",
            "[::1",
            "[]",
            "[::1]x",
            "[g]",
            "a:1:2",
            "[abc]",
            "[:::]",
            "[1:::2]",
            "[1::2::3]",
            "[12345::]",
            "[1:2:3:4:5:6:7]",
            "[1:2:3:4:5:6:7:8:9]",
            "[1::2:3:4:5:6:7:8]",
            "[:1::]",
            "[1::2:]",
            "[::1.2.3]",
            "[::1.2.3.256]",
            "[::01.2.3.4]",
            "[1.2.3.4::]",
            "[1:2:3:4:5:6:7:1.2.3.4]",
            "[fe80::1%25eth0]",
            "[v1.x]",
            "%",
            "%4",
            "%zz",
            "a%4:1",
            "a%",
        ] {
            let wire = std::format!("GET / HTTP/1.1\r\nHost: {host}\r\n\r\n");
            assert_eq!(state_of(wire.as_bytes()), failed(Host), "{host}");
        }
        assert_eq!(state_of(b"GET / HTTP/1.1\r\nX: y\r\n\r\n"), failed(Host));
        assert_eq!(
            state_of(b"GET / HTTP/1.1\r\nHost: a\r\nhost: a\r\n\r\n"),
            failed(Host)
        );
        // The second Host fails at its line, before the end of the head.
        let outcome = check(b"GET / HTTP/1.1\r\nHost: a\r\nHOST: b\r\nX");
        assert_eq!(outcome.state, failed(Host));
        assert_eq!(outcome.taken, 34);
    }

    #[test]
    fn content_length() {
        let outcome = check(&post("Content-Length: 5\r\n", b"hello"));
        assert_eq!((outcome.state, &outcome.body[..]), (DONE, &b"hello"[..]));
        let outcome = check(&post("Content-Length: 0005\r\n", b"hello"));
        assert_eq!((outcome.state, &outcome.body[..]), (DONE, &b"hello"[..]));
        assert_eq!(state_of(&post("Content-Length: 0\r\n", b"")), DONE);
        for value in ["", "+5", "-1", "5 5", "5,5", "5, 5", "0x5", "5a"] {
            let fields = std::format!("Content-Length: {value}\r\n");
            assert_eq!(state_of(&post(&fields, b"")), failed(Length), "{value}");
        }
        assert_eq!(
            state_of(&post(
                "Content-Length: 5\r\nContent-Length: 5\r\n",
                b"hello"
            )),
            failed(Length)
        );
        let outcome = check(&post("Content-Length: 5\r\n", b"hel"));
        assert_eq!(
            (outcome.state, &outcome.body[..]),
            (State::Body, &b"hel"[..])
        );
    }

    #[test]
    fn body_limit() {
        let fields = |n: u64| std::format!("Content-Length: {n}\r\n");
        let body = std::vec![7u8; MAX_BODY as usize];
        let outcome = run(&[&post(&fields(MAX_BODY), &body)], 1000);
        assert_eq!((outcome.state, outcome.body.len()), (DONE, body.len()));
        assert_eq!(
            run(&[&post(&fields(MAX_BODY - 1), &body)], 1000).state,
            DONE
        );
        assert_eq!(
            run(&[&post(&fields(MAX_BODY + 1), b"")], 8).state,
            failed(BodyTooLarge)
        );
        let huge = "9".repeat(40);
        assert_eq!(
            run(
                &[&post(&std::format!("Content-Length: {huge}\r\n"), b"")],
                8
            )
            .state,
            failed(BodyTooLarge)
        );
        // Chunked: the sum of the chunk sizes.
        for (total, state) in [(MAX_BODY, DONE), (MAX_BODY + 1, failed(BodyTooLarge))] {
            let half = total / 2;
            let mut body = std::format!("{half:x}\r\n").into_bytes();
            body.extend(std::iter::repeat_n(b'a', half as usize));
            body.extend_from_slice(std::format!("\r\n{:x}\r\n", total - half).as_bytes());
            body.extend(std::iter::repeat_n(b'b', (total - half) as usize));
            body.extend_from_slice(b"\r\n0\r\n\r\n");
            let outcome = run(&[&post("Transfer-Encoding: chunked\r\n", &body)], 4096);
            assert_eq!(outcome.state, state, "{total}");
        }
        let line = std::format!("{}\r\n", "f".repeat(30));
        assert_eq!(
            state_of(&post("Transfer-Encoding: chunked\r\n", line.as_bytes())),
            failed(BodyTooLarge)
        );
    }

    #[test]
    fn framing_conflicts() {
        assert_eq!(
            state_of(&post(
                "Content-Length: 1\r\nTransfer-Encoding: chunked\r\n",
                b""
            )),
            failed(LengthWithChunked)
        );
        assert_eq!(
            state_of(&post(
                "Transfer-Encoding: chunked\r\nContent-Length: 1\r\n",
                b""
            )),
            failed(LengthWithChunked)
        );
        assert_eq!(
            state_of(&post(
                "Transfer-Encoding: chunked\r\nTransfer-Encoding: chunked\r\n",
                b""
            )),
            failed(TransferCoding)
        );
        for value in [
            "gzip",
            "gzip, chunked",
            "chunked, chunked",
            "",
            "identity",
            "chunked;q=1",
        ] {
            let fields = std::format!("Transfer-Encoding: {value}\r\n");
            assert_eq!(
                state_of(&post(&fields, b"")),
                failed(TransferCoding),
                "{value}"
            );
        }
        let outcome = check(&post("Transfer-Encoding:  CHUNKED \r\n", b"0\r\n\r\n"));
        assert_eq!(outcome.state, DONE);
    }

    fn chunked(body: &[u8]) -> Outcome {
        check(&post("Transfer-Encoding: chunked\r\n", body))
    }

    #[test]
    fn chunked_bodies() {
        let outcome = chunked(b"5\r\nhello\r\n1;a=b\r\n \r\n00A ;x\r\n0123456789\r\n0\r\n\r\n");
        assert_eq!(
            (outcome.state, &outcome.body[..]),
            (DONE, &b"hello 0123456789"[..])
        );
        let outcome = chunked(b"3\r\nabc\r\n0\r\nX-T: 1\r\nY:\r\n\r\n");
        assert_eq!((outcome.state, &outcome.body[..]), (DONE, &b"abc"[..]));
        assert_eq!(chunked(b"0\r\n\r\n").state, DONE);
        for line in [
            &b"1;a"[..],
            b"1;a=b",
            b"1 ;a",
            b"1\t; \ta \t= \tb",
            b"1;a;b=c;d=\"x y\\\"z\"",
            b"1;a=\"\"",
            b"1;a=b ;c",
            b"1;a=\"q\" ;c",
            b"1;!#$%&'*+-.^_`|~=x",
        ] {
            let mut body = line.to_vec();
            body.extend_from_slice(b"\r\nz\r\n0\r\n\r\n");
            let outcome = chunked(&body);
            assert_eq!(
                (outcome.state, &outcome.body[..]),
                (DONE, &b"z"[..]),
                "{line:?}"
            );
        }
    }

    #[test]
    fn chunk_errors() {
        for body in [
            &b"\r\n"[..],
            b"g\r\n",
            b";\r\n",
            b" 5\r\n",
            b"5 x\r\n",
            b"5\n",
            b"5\rx",
            b"0x5\r\n",
            b"0\t \r\n",
            b"1 \r\n",
            b"1;\r\n",
            b"1; \r\n",
            b"1;;a\r\n",
            b"1;=b\r\n",
            b"1;a=\r\n",
            b"1;a= \r\n",
            b"1;a \r\n",
            b"1;a=b \r\n",
            b"1;a=b c\r\n",
            b"1;a=\"x\" \r\n",
            b"1;a=\"x\r\n",
            b"1;a=\"x\"y\r\n",
            b"1;a=b\"\r\n",
            b"1;a(b\r\n",
            b"1;a=\"\\\x01\"\r\n",
            b"1;a\nb\r\n",
        ] {
            assert_eq!(chunked(body).state, failed(ChunkLine), "{body:?}");
        }
        assert_eq!(chunked(b"1;\x01\r\n").state, failed(ChunkLine));
        assert_eq!(chunked(b"3\r\nabcd").state, failed(ChunkDataEnd));
        assert_eq!(chunked(b"3\r\nabc\rx").state, failed(ChunkDataEnd));
        assert_eq!(chunked(b"3\r\nabc\n").state, failed(ChunkDataEnd));
        for trailer in [
            &b" X: 1\r\n"[..],
            b"X 1\r\n",
            b"X\r\n",
            b": 1\r\n",
            b"\n",
            b"\rx",
            b"X: \x01\r\n",
            b"X: 1\n",
        ] {
            let mut body = b"0\r\n".to_vec();
            body.extend_from_slice(trailer);
            assert_eq!(chunked(&body).state, failed(Trailer), "{trailer:?}");
        }
    }

    #[test]
    fn chunk_line_limit() {
        let line = |len: usize| {
            let mut body = b"1;".to_vec();
            body.extend(std::iter::repeat_n(b'e', len - 2));
            body.extend_from_slice(b"\r\nz\r\n0\r\n\r\n");
            body
        };
        assert_eq!(chunked(&line(MAX_CHUNK_LINE - 1)).state, DONE);
        assert_eq!(chunked(&line(MAX_CHUNK_LINE)).state, DONE);
        assert_eq!(
            chunked(&line(MAX_CHUNK_LINE + 1)).state,
            failed(ChunkLineTooLong)
        );
        let zeros = std::format!("{}1\r\nz\r\n0\r\n\r\n", "0".repeat(MAX_CHUNK_LINE - 1));
        assert_eq!(chunked(zeros.as_bytes()).body, b"z");
    }

    #[test]
    fn trailer_limit() {
        // A trailer section of `len` bytes, the final CRLF included.
        let trailer = |len: usize| {
            let mut body = b"0\r\nX: ".to_vec();
            body.extend(std::iter::repeat_n(b'v', len - 7));
            body.extend_from_slice(b"\r\n\r\n");
            body
        };
        assert_eq!(chunked(&trailer(MAX_TRAILER - 1)).state, DONE);
        assert_eq!(chunked(&trailer(MAX_TRAILER)).state, DONE);
        assert_eq!(chunked(&trailer(MAX_TRAILER + 1)).state, failed(Trailer));
    }

    #[test]
    fn end_of_connection() {
        let mut parser = RequestParser::new();
        assert_eq!(parser.eof(), State::Closed);
        let mut parser = RequestParser::new();
        run_on(&mut parser, &[b"\r\n"], 8);
        assert_eq!(parser.eof(), State::Closed);
        for partial in [
            &b"\r"[..],
            b"G",
            b"GET / HTTP/1.1\r\n",
            b"GET / HTTP/1.1\r\nHost: a\r\n",
        ] {
            let mut parser = RequestParser::new();
            run_on(&mut parser, &[partial], 8);
            assert_eq!(parser.eof(), failed(Truncated), "{partial:?}");
        }
        for partial in [
            post("Content-Length: 2\r\n", b"a"),
            post("Transfer-Encoding: chunked\r\n", b"1\r\na\r\n"),
            post("Transfer-Encoding: chunked\r\n", b"0\r\n"),
            post("Transfer-Encoding: chunked\r\n", b"0\r\n\r"),
        ] {
            let mut parser = RequestParser::new();
            run_on(&mut parser, &[&partial], 8);
            assert_eq!(parser.eof(), failed(Truncated));
            // The head stays readable after a body failure.
            assert_eq!(parser.method(), Some(Method::Post));
        }
        let mut parser = RequestParser::new();
        run_on(&mut parser, &[&get("")], 8);
        assert_eq!(parser.eof(), DONE);
    }

    #[test]
    fn pipelined_requests() {
        let mut wire = post("Content-Length: 3\r\n", b"abc");
        wire.extend_from_slice(&post(
            "Transfer-Encoding: chunked\r\n",
            b"2\r\nde\r\n0\r\n\r\n",
        ));
        wire.extend_from_slice(&get("Connection: keep-alive, Close\r\n"));
        let mut parser = RequestParser::new();
        let mut out = [0u8; 64];
        let mut rest = &wire[..];
        let mut bodies = Vec::new();
        loop {
            let mut body = Vec::new();
            loop {
                let progress = parser.feed(rest, &mut out);
                body.extend_from_slice(&out[..progress.written]);
                rest = &rest[progress.consumed..];
                if progress.state != State::Body {
                    break;
                }
            }
            assert_eq!(parser.state(), DONE);
            bodies.push(body);
            if rest.is_empty() {
                break;
            }
            // Complete takes nothing more until the next request starts.
            assert_eq!(parser.feed(rest, &mut out).consumed, 0);
            assert!(parser.next_request());
        }
        assert_eq!(bodies, [&b"abc"[..], b"de", b""]);
        assert!(parser.wants_close());
        assert_eq!(parser.method(), Some(Method::Get));
    }

    #[test]
    fn no_reuse_after_failure() {
        let mut wire = post("Content-Length: 1\r\n", b"a");
        wire.splice(0..0, b"GET / HTTP/1.1\r\nX : 1\r\n\r\n".iter().copied());
        let mut parser = RequestParser::new();
        let outcome = run_on(&mut parser, &[&wire], 8);
        assert_eq!(outcome.state, failed(FieldLine));
        assert_eq!(outcome.taken, 23);
        assert_eq!(parser.feed(&wire[23..], &mut [0; 8]).consumed, 0);
        assert!(!parser.next_request());
        assert_eq!(parser.state(), failed(FieldLine));
        assert_eq!(parser.eof(), failed(FieldLine));
        // A body failure also ends the connection.
        let mut parser = RequestParser::new();
        run_on(
            &mut parser,
            &[&post("Transfer-Encoding: chunked\r\n", b"z\r\n")],
            8,
        );
        assert!(!parser.next_request());
        // Bad Host and bad chunk extensions also end the connection, and the
        // bytes behind them are never parsed as a new request.
        let next = get("");
        for bad in [
            std::format!("GET / HTTP/1.1\r\nHost: [abc]\r\n\r\n").into_bytes(),
            std::format!("GET / HTTP/1.1\r\nHost: a%4\r\n\r\n").into_bytes(),
            post("Transfer-Encoding: chunked\r\n", b"1;a \r\nz\r\n0\r\n\r\n"),
            post("Transfer-Encoding: chunked\r\n", b"1 \r\nz\r\n0\r\n\r\n"),
        ] {
            let mut wire = bad.clone();
            wire.extend_from_slice(&next);
            let mut parser = RequestParser::new();
            let outcome = run_on(&mut parser, &[&wire], 8);
            assert!(matches!(outcome.state, State::Failed(_)));
            assert!(outcome.taken < bad.len());
            assert_eq!(parser.feed(&wire[outcome.taken..], &mut [0; 8]).consumed, 0);
            assert!(!parser.next_request());
            assert_eq!(parser.state(), outcome.state);
        }
        let mut parser = RequestParser::new();
        run_on(
            &mut parser,
            &[&post("Transfer-Encoding: chunked\r\n", b"z\r\n")],
            8,
        );
        parser.reset();
        assert_eq!(run_on(&mut parser, &[&get("")], 8).state, DONE);
    }

    #[test]
    fn body_waits_for_room() {
        let wire = post("Content-Length: 4\r\n", b"wxyz");
        let mut parser = RequestParser::new();
        let head = wire.len() - 4;
        let progress = parser.feed(&wire, &mut []);
        assert_eq!((progress.consumed, progress.state), (head, State::Body));
        assert_eq!(parser.feed(&wire[head..], &mut []).consumed, 0);
        let mut out = [0u8; 3];
        let progress = parser.feed(&wire[head..], &mut out);
        assert_eq!(
            (progress.consumed, progress.written, &out[..]),
            (3, 3, &b"wxy"[..])
        );
        // Chunk framing is taken without room.
        let wire = post("Transfer-Encoding: chunked\r\n", b"1\r\na\r\n0\r\n\r\n");
        let mut parser = RequestParser::new();
        let mut out = [0u8; 1];
        let head = wire.len() - 11;
        let first = parser.feed(&wire, &mut out);
        assert_eq!(
            (first.consumed, first.written, first.state),
            (head, 0, State::Body)
        );
        let second = parser.feed(&wire[head..], &mut out);
        assert_eq!((second.written, second.state), (1, DONE));
        assert_eq!(second.consumed, 11);
    }

    /// The head is returned on its own, even when the body and a pipelined
    /// request arrive in the same buffer and `out` has room.
    #[test]
    fn head_boundary() {
        let next = get("");
        for (wire, body) in [
            (post("Content-Length: 3\r\n", b"abc"), 3),
            (
                post("Transfer-Encoding: chunked\r\n", b"3\r\nabc\r\n0\r\n\r\n"),
                13,
            ),
        ] {
            let head = wire.len() - body;
            let mut input = wire.clone();
            input.extend_from_slice(&next);
            let mut parser = RequestParser::new();
            let mut out = [0u8; 64];
            let first = parser.feed(&input, &mut out);
            assert_eq!(
                (first.consumed, first.written, first.state),
                (head, 0, State::Body)
            );
            assert_eq!(parser.method(), Some(Method::Post));
            assert_eq!(parser.received(), 0);
            let second = parser.feed(&input[head..], &mut out);
            assert_eq!(
                (second.consumed, second.written, second.state),
                (body, 3, DONE)
            );
            assert_eq!(&out[..3], b"abc");
            // The pipelined request is untouched until the next one starts.
            let rest = &input[wire.len()..];
            assert_eq!(rest, &next[..]);
            assert_eq!(parser.feed(rest, &mut out).consumed, 0);
            assert!(parser.next_request());
            let third = parser.feed(rest, &mut out);
            assert_eq!(
                (third.consumed, third.written, third.state),
                (next.len(), 0, DONE)
            );
            assert_eq!(parser.method(), Some(Method::Get));
        }
        // The case from the review: the head ends at its blank line.
        let input = b"POST / HTTP/1.1\r\nHost: a\r\nContent-Length: 3\r\n\r\nabcGET";
        let first = RequestParser::new().feed(input, &mut [0u8; 16]);
        assert_eq!(
            (first.consumed, first.written, first.state),
            (input.len() - 6, 0, State::Body)
        );
    }

    #[test]
    fn statuses() {
        assert_eq!(HeadTooLarge.status(), 431);
        assert_eq!(TooManyFields.status(), 431);
        assert_eq!(TargetTooLong.status(), 414);
        assert_eq!(BodyTooLarge.status(), 413);
        assert_eq!(Version.status(), 505);
        assert_eq!(RequestError::Method.status(), 501);
        assert_eq!(TransferCoding.status(), 501);
        assert_eq!(Host.status(), 400);
        assert_eq!(Truncated.status(), 400);
    }
}
