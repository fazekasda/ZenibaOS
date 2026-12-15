// SPDX-License-Identifier: Apache-2.0
//! Incremental parser for legacy HTTP response heads: status and length rules,
//! with ambiguous framing and overflow rejected. Plan row N37.
//!
//! The contract is `_read_head` and `_parse_head` in the V1 service,
//! `experiment/network-service/zeniba_net.py`. The parser keeps the bytes of
//! the head and judges them once the blank line has arrived, as V1 does. The
//! order of the checks is therefore the order within the head, not the order
//! of arrival: a head that never ends is too long or truncated whatever bytes
//! it holds, and a forbidden byte in the last line wins over a bad status
//! line.
//!
//! V1 accepts these heads although RFC 9112 or RFC 9110 tells a server not to
//! send them. They stay accepted:
//! - a status line that ends right after the code, without the space,
//! - repeated Content-Length lines with the same number (the RFC lets a
//!   recipient choose to accept them),
//! - repeated lines of a field that allows only one. For any repeated field
//!   lookup returns the last line, not a joined list, see
//!   [`HeadParser::header`],
//! - `Content-Encoding: identity`.

/// Head size after which V1 gives up, counted from the first byte of the
/// status line. See [`HeadParser::feed`] for the exact edge.
pub const MAX_HEAD: usize = 2048;
/// Number of different header names that lookup remembers.
pub const MAX_HEADERS: usize = 16;
/// Stored part of a header value in bytes. The rest is cut off.
pub const MAX_HEADER_VALUE: usize = 128;
/// Longest Content-Length value in digits, leading zeros included.
pub const MAX_LENGTH_DIGITS: usize = 10;

/// V1 reads one byte more than the limit before it fails.
const HEAD_STORAGE: usize = MAX_HEAD + 1;

const CRLF: &[u8] = b"\r\n";
const HEAD_END: &[u8] = b"\r\n\r\n";

/// How the body after a complete head is delimited.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Framing {
    /// Content-Length, at most ten digits, so it can exceed 32 bits.
    Length(u64),
    /// `Transfer-Encoding: chunked` alone on HTTP/1.1.
    Chunked,
}

/// Why V1 ends a transfer with code `protocol`. The value is the detail V1
/// reports; `docs/network-service.md` lists them. Details from 12 on belong to
/// the body.
#[repr(u8)]
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum ProtocolError {
    /// No end of head within the limit.
    HeadTooLong = 1,
    /// A byte other than visible ASCII, space or tab, or a lone CR or LF.
    ForbiddenByte = 2,
    /// The line does not start with `HTTP/1.0 ` or `HTTP/1.1 `.
    Version = 3,
    /// The code is not three digits followed by a space or the end of the line.
    StatusCode = 4,
    /// A header line without a valid name, or a folded line.
    HeaderLine = 5,
    /// Anything but one `chunked` on HTTP/1.1.
    TransferEncoding = 6,
    /// A content coding other than `identity`.
    ContentEncoding = 7,
    /// Neither a length nor chunked. V1 does not read until the close.
    NoFraming = 8,
    /// Not one to ten ASCII digits.
    LengthValue = 9,
    /// Two lengths that differ.
    LengthConflict = 10,
    /// A length together with chunked.
    LengthWithChunked = 11,
}

/// Why a head was refused.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum HeadError {
    /// V1 code `protocol`, with the detail as the value of the variant.
    Protocol(ProtocolError),
    /// V1 code `http`: a clean status line with a status other than 200, which
    /// is the detail. The header lines were checked only for forbidden bytes.
    Status(u16),
}

/// State of the parser after the bytes fed so far.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum HeadState {
    /// The head is not complete. If the connection ends now, V1 reports
    /// `truncated` with [`HeadParser::received`] as the detail.
    NeedMore,
    /// The head is valid, with status 200. The next byte belongs to the body.
    Complete(Framing),
    /// The head was refused. The parser takes no more bytes.
    Failed(HeadError),
}

/// Position of a remembered header in the stored head.
#[derive(Copy, Clone)]
struct Field {
    name_at: u16,
    name_len: u16,
    value_at: u16,
    value_len: u8,
}

impl Field {
    const EMPTY: Self = Self {
        name_at: 0,
        name_len: 0,
        value_at: 0,
        value_len: 0,
    };

    fn name<'a>(&self, head: &'a [u8]) -> &'a [u8] {
        slice(head, self.name_at, usize::from(self.name_len))
    }

    fn value<'a>(&self, head: &'a [u8]) -> &'a [u8] {
        slice(head, self.value_at, usize::from(self.value_len))
    }
}

/// Remembered headers, the first `count` of `slots`.
struct Fields {
    slots: [Field; MAX_HEADERS],
    count: usize,
}

impl Fields {
    fn find(&self, head: &[u8], name: &[u8]) -> Option<usize> {
        self.slots
            .iter()
            .take(self.count)
            .position(|field| field.name(head).eq_ignore_ascii_case(name))
    }

    /// A known name takes the new value, also when the table is full. A new
    /// name past the limit is dropped without an error.
    fn remember(&mut self, head: &[u8], field: Field) {
        let known = self.find(head, field.name(head));
        if let Some(slot) = self.slots.get_mut(known.unwrap_or(self.count)) {
            *slot = field;
            if known.is_none() {
                self.count += 1;
            }
        }
    }
}

/// The parser and the head it stores: 2,208 bytes. Keep it in fixed storage
/// and use [`HeadParser::reset`] for the next response instead of copying a
/// new one over it.
pub struct HeadParser {
    state: HeadState,
    len: usize,
    fields: Fields,
    status: u16,
    buf: [u8; HEAD_STORAGE],
}

#[cfg(target_pointer_width = "32")]
const _: () = assert!(core::mem::size_of::<HeadParser>() == 2208);

impl Default for HeadParser {
    fn default() -> Self {
        Self::new()
    }
}

impl HeadParser {
    pub const fn new() -> Self {
        Self {
            state: HeadState::NeedMore,
            len: 0,
            fields: Fields {
                slots: [Field::EMPTY; MAX_HEADERS],
                count: 0,
            },
            status: 0,
            buf: [0; HEAD_STORAGE],
        }
    }

    /// Starts a new head in place. Old bytes stay in the buffer but cannot be
    /// read through the parser.
    pub fn reset(&mut self) {
        self.state = HeadState::NeedMore;
        self.len = 0;
        self.fields.count = 0;
        self.status = 0;
    }

    /// Takes received bytes up to the end of the head and returns how many it
    /// took, with the new state. The rest of `input` belongs to the body.
    /// After `Complete` or `Failed` it takes nothing and repeats the state.
    ///
    /// V1 looks for the end of the head before it checks the size, and it
    /// checks the size after one byte more than the limit. So a head of 2,049
    /// bytes including the blank line is accepted, and 2,049 bytes without the
    /// end fail.
    pub fn feed(&mut self, input: &[u8]) -> (usize, HeadState) {
        let mut taken = 0;
        for &byte in input {
            if self.state != HeadState::NeedMore {
                break;
            }
            // Never out of range: the state changes when the buffer is full.
            let Some(slot) = self.buf.get_mut(self.len) else {
                break;
            };
            *slot = byte;
            self.len += 1;
            taken += 1;
            let stored = self.buf.get(..self.len).unwrap_or_default();
            if let Some(head) = stored.strip_suffix(HEAD_END) {
                self.state = match parse(head, &mut self.status, &mut self.fields) {
                    Ok(framing) => HeadState::Complete(framing),
                    Err(error) => HeadState::Failed(error),
                };
            } else if self.len > MAX_HEAD {
                self.state = HeadState::Failed(HeadError::Protocol(ProtocolError::HeadTooLong));
            }
        }
        (taken, self.state)
    }

    pub fn state(&self) -> HeadState {
        self.state
    }

    /// Bytes taken since the start of this head.
    pub fn received(&self) -> usize {
        self.len
    }

    /// The status code, or 0 until a complete head has a valid status line. As
    /// in V1 it stays readable when a later check refuses the head.
    pub fn status(&self) -> u16 {
        self.status
    }

    /// The value of a remembered header of a complete head. The case of `name`
    /// does not matter. Spaces and tabs around the value are removed, then it
    /// is cut to [`MAX_HEADER_VALUE`] bytes.
    ///
    /// Only the first [`MAX_HEADERS`] different names are remembered. If a name
    /// repeats, the last value wins. Transfer-Encoding is never remembered.
    /// This copy is for the caller; framing was decided from the full lines.
    pub fn header(&self, name: &[u8]) -> Option<&[u8]> {
        if !matches!(self.state, HeadState::Complete(_)) {
            return None;
        }
        let index = self.fields.find(&self.buf, name)?;
        Some(self.fields.slots.get(index)?.value(&self.buf))
    }
}

/// Judges `head`, every byte before the first CRLF CRLF. Lines end only at
/// CRLF, and the bytes are checked before any line is interpreted, so a lone
/// CR or LF cannot hide a field that another parser would see.
fn parse(head: &[u8], status: &mut u16, fields: &mut Fields) -> Result<Framing, HeadError> {
    let protocol = |error| Err(HeadError::Protocol(error));
    if !lines(head).all(|(_, line)| line.iter().all(|&b| is_text(b))) {
        return protocol(ProtocolError::ForbiddenByte);
    }
    let mut lines = lines(head);
    let (_, status_line) = lines.next().unwrap_or_default();
    let (http_1_1, code) = parse_status_line(status_line).map_err(HeadError::Protocol)?;
    *status = code;
    if code != 200 {
        return Err(HeadError::Status(code));
    }

    let mut length = None;
    let mut codings = 0_usize;
    let mut chunked = false;
    for (line_at, line) in lines {
        // No folded lines, and no space between the name and the colon.
        let Some(colon) = line.iter().position(|&b| b == b':') else {
            return protocol(ProtocolError::HeaderLine);
        };
        let (name, rest) = line.split_at_checked(colon).unwrap_or_default();
        if name.is_empty() || !name.iter().all(|&b| is_token(b)) {
            return protocol(ProtocolError::HeaderLine);
        }
        let padded = trim_start(rest.get(1..).unwrap_or_default());
        let value_at = line_at + line.len() - padded.len();
        let value = trim_end(padded);
        if name.eq_ignore_ascii_case(b"transfer-encoding") {
            // Decided after the last line. The field is not remembered.
            codings += 1;
            chunked = value.eq_ignore_ascii_case(b"chunked");
            continue;
        }
        if name.eq_ignore_ascii_case(b"content-encoding")
            && !value.eq_ignore_ascii_case(b"identity")
        {
            return protocol(ProtocolError::ContentEncoding);
        }
        if name.eq_ignore_ascii_case(b"content-length") {
            let Some(number) = parse_length(value) else {
                return protocol(ProtocolError::LengthValue);
            };
            if length.is_some_and(|earlier| earlier != number) {
                return protocol(ProtocolError::LengthConflict);
            }
            length = Some(number);
        }
        // Lossless: positions are below HEAD_STORAGE, the value length is cut.
        let field = Field {
            name_at: line_at as u16,
            name_len: name.len() as u16,
            value_at: value_at as u16,
            value_len: value.len().min(MAX_HEADER_VALUE) as u8,
        };
        fields.remember(head, field);
    }

    if codings > 0 {
        if codings != 1 || !chunked || !http_1_1 {
            return protocol(ProtocolError::TransferEncoding);
        }
        if length.is_some() {
            return protocol(ProtocolError::LengthWithChunked);
        }
        return Ok(Framing::Chunked);
    }
    match length {
        Some(length) => Ok(Framing::Length(length)),
        None => protocol(ProtocolError::NoFraming),
    }
}

/// `HTTP/1.0` or `HTTP/1.1`, one space, three digits, then the end of the line
/// or a space and any reason. Returns whether it is HTTP/1.1, and the code.
fn parse_status_line(line: &[u8]) -> Result<(bool, u16), ProtocolError> {
    let (http_1_1, rest) = if let Some(rest) = line.strip_prefix(b"HTTP/1.1 ") {
        (true, rest)
    } else if let Some(rest) = line.strip_prefix(b"HTTP/1.0 ") {
        (false, rest)
    } else {
        return Err(ProtocolError::Version);
    };
    let (digits, reason) = rest.split_at_checked(3).ok_or(ProtocolError::StatusCode)?;
    // RFC 9112 requires the space after the code even without a reason. V1
    // does not.
    if !matches!(reason.first(), None | Some(b' ')) {
        return Err(ProtocolError::StatusCode);
    }
    let code = parse_digits(digits).and_then(|code| u16::try_from(code).ok());
    Ok((http_1_1, code.ok_or(ProtocolError::StatusCode)?))
}

/// Lists, signs, spaces and longer values are ambiguous and give `None`.
fn parse_length(value: &[u8]) -> Option<u64> {
    if value.is_empty() || value.len() > MAX_LENGTH_DIGITS {
        return None;
    }
    parse_digits(value)
}

fn parse_digits(digits: &[u8]) -> Option<u64> {
    digits.iter().try_fold(0_u64, |number, &b| {
        if !b.is_ascii_digit() {
            return None;
        }
        number.checked_mul(10)?.checked_add(u64::from(b - b'0'))
    })
}

/// The lines of `head` with their positions, split at CRLF only.
fn lines(head: &[u8]) -> impl Iterator<Item = (usize, &[u8])> {
    let mut next = Some(0);
    core::iter::from_fn(move || {
        let at = next?;
        let rest = head.get(at..)?;
        let end = rest.windows(CRLF.len()).position(|pair| pair == CRLF);
        next = end.map(|end| at + end + CRLF.len());
        Some((at, rest.get(..end.unwrap_or(rest.len()))?))
    })
}

fn slice(head: &[u8], at: u16, len: usize) -> &[u8] {
    let at = usize::from(at);
    head.get(at..at + len).unwrap_or_default()
}

fn trim_start(mut value: &[u8]) -> &[u8] {
    while let [b' ' | b'\t', rest @ ..] = value {
        value = rest;
    }
    value
}

fn trim_end(mut value: &[u8]) -> &[u8] {
    while let [rest @ .., b' ' | b'\t'] = value {
        value = rest;
    }
    value
}

/// Visible ASCII, space or tab.
fn is_text(byte: u8) -> bool {
    matches!(byte, b'\t' | b' '..=b'~')
}

/// A character of an RFC 9110 token.
fn is_token(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&byte)
}

#[cfg(test)]
mod tests {
    use super::ProtocolError::*;
    use super::*;

    const OK: &[u8] = b"HTTP/1.1 200 OK\r\n";
    const BODY: &[u8] = b"abc\r\n\r\n";

    /// Everything a caller can see after a head.
    #[derive(Clone, Debug, Eq, PartialEq)]
    struct Outcome {
        state: HeadState,
        received: usize,
        status: u16,
        headers: Vec<(Vec<u8>, Vec<u8>)>,
    }

    fn outcome(parser: &HeadParser) -> Outcome {
        let mut headers = Vec::new();
        if let HeadState::Complete(_) = parser.state() {
            for field in &parser.fields.slots[..parser.fields.count] {
                let name = field.name(&parser.buf);
                let value = parser.header(name).unwrap();
                assert_eq!(value, field.value(&parser.buf));
                headers.push((name.to_ascii_lowercase(), value.to_vec()));
            }
        }
        Outcome {
            state: parser.state(),
            received: parser.received(),
            status: parser.status(),
            headers,
        }
    }

    /// Feeds the pieces and checks the count the parser reports for each.
    fn run<'a>(parser: &mut HeadParser, pieces: impl IntoIterator<Item = &'a [u8]>) -> Outcome {
        parser.reset();
        for piece in pieces {
            let before = parser.received();
            let (taken, state) = parser.feed(piece);
            assert_eq!(taken, parser.received() - before);
            assert_eq!(state, parser.state());
            assert!(taken == piece.len() || state != HeadState::NeedMore);
        }
        // A finished parser takes nothing more.
        if parser.state() != HeadState::NeedMore {
            assert_eq!(parser.feed(b"HTTP"), (0, parser.state()));
        }
        outcome(parser)
    }

    /// Feeds `data` whole, byte by byte and split at every position. All runs
    /// must agree.
    fn feed_all(data: &[u8]) -> Outcome {
        let mut parser = HeadParser::new();
        let whole = run(&mut parser, [data]);
        assert_eq!(run(&mut parser, data.chunks(1)), whole, "byte by byte");
        for at in 0..=data.len() {
            let (first, second) = data.split_at(at);
            assert_eq!(run(&mut parser, [first, second]), whole, "split at {at}");
        }
        whole
    }

    /// Runs a head that includes its blank line, with body bytes behind it.
    fn run_head(head: &[u8]) -> Outcome {
        let result = feed_all(&[head, BODY].concat());
        assert_eq!(result.received, head.len(), "body bytes were taken");
        result
    }

    fn head(lines: &[u8]) -> Vec<u8> {
        [OK, lines, HEAD_END].concat()
    }

    fn accepts(head: &[u8], framing: Framing) -> Outcome {
        let result = run_head(head);
        assert_eq!(
            (result.state, result.status),
            (HeadState::Complete(framing), 200),
            "{}",
            head.escape_ascii()
        );
        result
    }

    fn refuses(head: &[u8], error: ProtocolError) -> Outcome {
        let result = run_head(head);
        assert_eq!(
            result.state,
            HeadState::Failed(HeadError::Protocol(error)),
            "{}",
            head.escape_ascii()
        );
        // V1 stores the status before it looks at the header lines.
        let status = if (error as u8) <= 4 { 0 } else { 200 };
        assert_eq!(result.status, status);
        result
    }

    fn value<'a>(result: &'a Outcome, name: &str) -> Option<&'a [u8]> {
        let mut found = result.headers.iter().filter(|(n, _)| n == name.as_bytes());
        let value = found.next().map(|(_, value)| value.as_slice());
        assert!(found.next().is_none());
        value
    }

    /// `count` lines `X-F0: v` and so on, each with its CRLF.
    fn filler(count: usize) -> Vec<u8> {
        (0..count)
            .flat_map(|i| format!("X-F{i}: v\r\n").into_bytes())
            .collect()
    }

    /// A valid head of exactly `size` bytes, blank line included.
    fn sized(size: usize) -> Vec<u8> {
        let frame = head(b"Content-Length: 3\r\nX: ").len();
        let value = vec![b'a'; size - frame];
        head(&[b"Content-Length: 3\r\nX: ".as_slice(), &value].concat())
    }

    // mpy_head.py CASES, in its order.
    #[test]
    fn mpy_head_cases() {
        let length = Framing::Length(3);
        let result = accepts(&head(b"Content-Length: 3\r\nX-A: a\tb "), length);
        assert_eq!(value(&result, "content-length"), Some(b"3".as_slice()));
        assert_eq!(value(&result, "x-a"), Some(b"a\tb".as_slice()));
        accepts(b"HTTP/1.0 200\r\ncontent-length:3\r\n\r\n", length);
        accepts(b"HTTP/1.1 200 \r\nContent-Length: 3\r\n\r\n", length);
        let cases: [(&[u8], ProtocolError); 10] = [
            (
                b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nX-A: a\nContent-Length: 9",
                ForbiddenByte,
            ),
            (
                b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nX-A: a\rTransfer-Encoding: chunked",
                ForbiddenByte,
            ),
            (
                b"HTTP/1.1 200 OK\nTransfer-Encoding: chunked\r\nContent-Length: 3",
                ForbiddenByte,
            ),
            (
                b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nX-A: a\x00b",
                ForbiddenByte,
            ),
            (
                b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nX-A: caf\xc3\xa9",
                ForbiddenByte,
            ),
            (b"HTTP/1.abc +200 OK\r\nContent-Length: 3", Version),
            (b"HTTP/2 200 OK\r\nContent-Length: 3", Version),
            (b"HTTP/1.1 +200 OK\r\nContent-Length: 3", StatusCode),
            (b"HTTP/1.1 2000 OK\r\nContent-Length: 3", StatusCode),
            (b"HTTP/1.1 200\tOK\r\nContent-Length: 3", StatusCode),
        ];
        for (lines, error) in cases {
            refuses(&[lines, HEAD_END].concat(), error);
        }
        let result = run_head(b"HTTP/1.1 404 Nope\r\nContent-Length: 0\r\n\r\n");
        assert_eq!(result.state, HeadState::Failed(HeadError::Status(404)));
        assert_eq!(result.status, 404);
    }

    // test_http_errors
    #[test]
    fn http_errors() {
        let result = run_head(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n");
        assert_eq!(result.state, HeadState::Failed(HeadError::Status(404)));
        refuses(
            &head(b"Transfer-Encoding: chunked, identity"),
            TransferEncoding,
        );
        // The length is not used as a fallback for an unsupported coding.
        refuses(
            &head(b"Content-Length: 3\r\nTransfer-Encoding: identity"),
            TransferEncoding,
        );
        refuses(
            &head(b"Content-Encoding: gzip\r\nContent-Length: 1"),
            ContentEncoding,
        );
        refuses(&head(b"X: y"), NoFraming);
        refuses(&head(b"Content-Length: ten"), LengthValue);
        refuses(&head(b"broken"), HeaderLine);
        let result = feed_all(&[OK, b"X: ", &[b'a'; 3000]].concat());
        assert_eq!(
            result.state,
            HeadState::Failed(HeadError::Protocol(HeadTooLong))
        );
        assert_eq!((result.received, result.status), (2049, 0));
    }

    // test_empty_body
    #[test]
    fn zero_length() {
        accepts(&head(b"Content-Length: 0"), Framing::Length(0));
    }

    // test_conflicting_content_length_rejected
    #[test]
    fn conflicting_lengths() {
        refuses(
            &head(b"Content-Length: 9\r\nContent-Length: 3"),
            LengthConflict,
        );
        refuses(
            &head(b"Content-Length: 3\r\nContent-Length: 9"),
            LengthConflict,
        );
    }

    // test_repeated_equal_content_length_accepted
    #[test]
    fn repeated_equal_lengths() {
        accepts(
            &head(b"Content-Length: 3\r\ncontent-length:3"),
            Framing::Length(3),
        );
        // The numbers are compared, not the text. The last text is stored.
        let result = accepts(
            &head(b"Content-Length: 3\r\nContent-Length: 03"),
            Framing::Length(3),
        );
        assert_eq!(value(&result, "content-length"), Some(b"03".as_slice()));
    }

    // test_framing_beyond_header_storage_limit, and 15, 16 and 17 headers.
    #[test]
    fn header_count_limit() {
        let length = b"Content-Length: 9".as_slice();
        for (before, kept) in [(14, true), (15, true), (16, false)] {
            let result = accepts(
                &head(&[&filler(before), length].concat()),
                Framing::Length(9),
            );
            assert_eq!(result.headers.len(), MAX_HEADERS.min(before + 1));
            assert_eq!(value(&result, "content-length").is_some(), kept);
        }
        // A conflict past the limit still counts.
        let conflict = b"Content-Length: 3\r\nContent-Length: 9".as_slice();
        refuses(&head(&[&filler(15), conflict].concat()), LengthConflict);
        refuses(&head(&[&filler(16), conflict].concat()), LengthConflict);
        refuses(
            &head(&[&filler(16), b"Transfer-Encoding: gzip".as_slice()].concat()),
            TransferEncoding,
        );
        // A full table still updates a known name.
        let result = accepts(
            &head(&[&filler(16), b"x-f3: new\r\n".as_slice(), length].concat()),
            Framing::Length(9),
        );
        assert_eq!(result.headers.len(), MAX_HEADERS);
        assert_eq!(value(&result, "x-f3"), Some(b"new".as_slice()));
        // Transfer-Encoding takes no place in the table.
        let lines = [b"Transfer-Encoding: chunked\r\n", &*filler(15), b"Last: 1"].concat();
        let result = accepts(&head(&lines), Framing::Chunked);
        assert_eq!(value(&result, "last"), Some(b"1".as_slice()));
        assert_eq!(value(&result, "transfer-encoding"), None);
    }

    // test_framing_beyond_value_storage_limit
    #[test]
    fn length_is_judged_in_full() {
        let hidden = [b"Content-Length: ".as_slice(), &[b'0'; 128], b"9"].concat();
        refuses(&head(&hidden), LengthValue);
        accepts(&head(b"Content-Length: 0000000003"), Framing::Length(3));
        refuses(&head(b"Content-Length: 00000000003"), LengthValue);
    }

    #[test]
    fn length_overflow() {
        for number in [4_294_967_295_u64, 4_294_967_296, 9_999_999_999] {
            let line = format!("Content-Length: {number}");
            accepts(&head(line.as_bytes()), Framing::Length(number));
        }
        for text in ["10000000000", "18446744073709551616"] {
            let line = format!("Content-Length: {text}");
            refuses(&head(line.as_bytes()), LengthValue);
        }
        assert_eq!(parse_digits(b"18446744073709551615"), Some(u64::MAX));
        assert_eq!(parse_digits(b"18446744073709551616"), None);
    }

    #[test]
    fn value_limit() {
        for size in [127, 128, 129] {
            // The padding does not count.
            let lines = [
                b"Content-Length: 3\r\nX-A: \t ".as_slice(),
                &vec![b'a'; size - 1],
                b"z \t",
            ]
            .concat();
            let result = accepts(&head(&lines), Framing::Length(3));
            let mut expected = vec![b'a'; size - 1];
            expected.push(b'z');
            expected.truncate(MAX_HEADER_VALUE);
            assert_eq!(value(&result, "x-a"), Some(expected.as_slice()));
        }
        // A cut can leave a space at the end, because V1 trims first.
        let lines = [
            b"Content-Length: 3\r\nX-A: ".as_slice(),
            &[b'a'; 127],
            b" b",
        ]
        .concat();
        let result = accepts(&head(&lines), Framing::Length(3));
        assert_eq!(value(&result, "x-a").unwrap().last(), Some(&b' '));
        // Content-Encoding is judged in full as well.
        let lines = [b"Content-Encoding: identity".as_slice(), &[b'y'; 128]].concat();
        refuses(&head(&lines), ContentEncoding);
    }

    // test_malformed_framing_rejected
    #[test]
    fn malformed_framing() {
        let cases: [(&[u8], ProtocolError); 10] = [
            (b"Content-Length: 3, 3", LengthValue),
            (b"Content-Length: +3", LengthValue),
            (b"Content-Length: -1", LengthValue),
            (b"Content-Length: 3 3", LengthValue),
            (b"Content-Length: ", LengthValue),
            (b"Content-Length: 0x3", LengthValue),
            (b"Content-Length : 3", HeaderLine),
            (b"Content-Length: 3\r\n  9", HeaderLine),
            (b"Content-Length: 3\r\n\tX: y", HeaderLine),
            (
                b"Content-Length: 3\r\nTransfer-Encoding: chunked",
                LengthWithChunked,
            ),
        ];
        for (lines, error) in cases {
            refuses(&head(lines), error);
        }
        refuses(&head(b"Content-Length: 3\r\n: y"), HeaderLine);
        refuses(&head(b"Content-Length: 3\r\nX(Y): z"), HeaderLine);
        accepts(
            &head(b"Content-Length: 3\r\n!#$%&'*+-.^_`|~: y"),
            Framing::Length(3),
        );
    }

    // test_chunked_with_content_length_rejected
    #[test]
    fn chunked_with_length() {
        refuses(
            &head(b"Transfer-Encoding: chunked\r\nContent-Length: 3"),
            LengthWithChunked,
        );
        refuses(
            &head(b"Content-Length: 3\r\nTransfer-Encoding: chunked"),
            LengthWithChunked,
        );
    }

    // test_chunked_transfer_codings
    #[test]
    fn transfer_codings() {
        for value in [
            "gzip",
            "gzip, chunked",
            "chunked, gzip",
            "identity",
            "",
            "chunked\r\nTransfer-Encoding: chunked",
            "gzip\r\nTransfer-Encoding: chunked",
        ] {
            let line = format!("Transfer-Encoding: {value}");
            refuses(&head(line.as_bytes()), TransferEncoding);
        }
        refuses(
            b"HTTP/1.0 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n",
            TransferEncoding,
        );
        accepts(&head(b"Transfer-Encoding: Chunked"), Framing::Chunked);
        accepts(&head(b"TRANSFER-ENCODING:\tchunked "), Framing::Chunked);
    }

    // test_bare_cr_or_lf_cannot_hide_framing
    #[test]
    fn forbidden_bytes() {
        let cases: [&[u8]; 10] = [
            b"Content-Length: 3\r\nX-A: a\nContent-Length: 9",
            b"Content-Length: 3\r\nX-A: a\rContent-Length: 9",
            b"Content-Length: 3\r\nX-A: a\nTransfer-Encoding: chunked",
            b"Content-Length: 3\r\nX-A: a\rTransfer-Encoding: chunked",
            b"X-A: a\nContent-Length: 9\r\nContent-Length: 3",
            b"Content-Length: 3\nTransfer-Encoding: chunked",
            b"Content-Length: 3\r\nX-A: a\n",
            b"Content-Length: 3\r\nX-A: a\r",
            b"Content-Length: 3\r\nX-A: caf\xc3\xa9",
            b"\n\r\nContent-Length: 3",
        ];
        for lines in cases {
            refuses(&head(lines), ForbiddenByte);
        }
        let cases: [&[u8]; 5] = [
            b"HTTP/1.1 200 OK\nTransfer-Encoding: chunked\r\nContent-Length: 3\r\n\r\n",
            b"HTTP/1.1 200 OK\rContent-Length: 9\r\nContent-Length: 3\r\n\r\n",
            b"HTTP/1.1 200 \nContent-Length: 3\r\n\r\n",
            b"HTTP/1.1 200 \xc3\x96K\r\nContent-Length: 3\r\n\r\n",
            b"\n\r\n\r\n",
        ];
        for head in cases {
            refuses(head, ForbiddenByte);
        }
        // Every byte value inside a header value.
        for byte in 0..=u8::MAX {
            let lines = [b"Content-Length: 3\r\nX-A: a".as_slice(), &[byte], b"b"].concat();
            if byte == b'\t' || (0x20..=0x7e).contains(&byte) {
                accepts(&head(&lines), Framing::Length(3));
            } else {
                refuses(&head(&lines), ForbiddenByte);
            }
        }
    }

    // test_status_line_is_strict
    #[test]
    fn status_line_is_strict() {
        let cases: [(&[u8], ProtocolError); 17] = [
            (b"HTTP/1.abc +200 OK", Version),
            (b"HTTP/1.2 200 OK", Version),
            (b"HTTP/2 200 OK", Version),
            (b"http/1.1 200 OK", Version),
            (b" HTTP/1.1 200 OK", Version),
            (b"HTTP/1.1  200 OK", StatusCode),
            (b"HTTP/1.1 +200 OK", StatusCode),
            (b"HTTP/1.1 -200 OK", StatusCode),
            (b"HTTP/1.1 2000 OK", StatusCode),
            (b"HTTP/1.1 20 OK", StatusCode),
            (b"HTTP/1.1 200OK", StatusCode),
            (b"HTTP/1.1 200\tOK", StatusCode),
            (b"HTTP/1.1 0x2 OK", StatusCode),
            (b"HTTP/1.1", Version),
            (b"HTTP/1.1 ", StatusCode),
            (b"HTTP/1.1 20", StatusCode),
            (b"", Version),
        ];
        for (line, error) in cases {
            refuses(&[line, b"\r\nContent-Length: 3\r\n\r\n"].concat(), error);
        }
        refuses(b"\r\n\r\n", Version);
    }

    // test_supported_heads_accepted
    #[test]
    fn supported_heads() {
        let heads: [&[u8]; 5] = [
            b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\nX-A: a\tb \r\n\r\n",
            b"HTTP/1.0 200 OK\r\nContent-Length: 1000\r\n\r\n",
            b"HTTP/1.1 200\r\nContent-Length:1000\r\n\r\n",
            b"HTTP/1.1 200 \r\nContent-Length: 1000\r\n\r\n",
            b"HTTP/1.1 200 All\tgood ~!\r\ncontent-length: \t1000\t\r\nContent-Encoding: identity\r\n\r\n",
        ];
        for head in heads {
            let result = accepts(head, Framing::Length(1000));
            assert_eq!(value(&result, "content-length"), Some(b"1000".as_slice()));
        }
    }

    // test_http_status_after_octet_check
    #[test]
    fn status_after_byte_check() {
        refuses(
            b"HTTP/1.1 404 Not Found\r\nX: a\nB: c\r\n\r\n",
            ForbiddenByte,
        );
        // The header lines of an HTTP error are not interpreted.
        for (line, code) in [
            ("000", 0),
            ("100 Continue", 100),
            ("204", 204),
            ("999", 999),
        ] {
            let head = format!("HTTP/1.0 {line}\r\nbroken\r\n\r\n");
            let result = run_head(head.as_bytes());
            assert_eq!(result.state, HeadState::Failed(HeadError::Status(code)));
            assert_eq!(result.status, code);
        }
    }

    // The first bad line decides, and the framing as a whole comes last.
    #[test]
    fn order_of_checks() {
        refuses(&head(b"broken\r\nContent-Length: x"), HeaderLine);
        refuses(&head(b"Content-Length: x\r\nbroken"), LengthValue);
        refuses(
            &head(b"Transfer-Encoding: gzip\r\nContent-Encoding: gzip"),
            ContentEncoding,
        );
        refuses(
            &head(b"Content-Length: 3\r\nTransfer-Encoding: gzip"),
            TransferEncoding,
        );
        refuses(b"HTTP/3 x\r\nX: \x00\r\n\r\n", ForbiddenByte);
    }

    // The heads of the replay fixtures in experiment/netnative/test/legacy,
    // which tools/paced-fixture/fixture.py sends, and of the test peers.
    #[test]
    fn replay_fixture_heads() {
        let first = "Server: ZenibaPacedFixture/1 Python/3.13.0\r\n\
                     Date: Tue, 15 Dec 2026 12:00:00 GMT\r\n\
                     Content-Type: application/octet-stream\r\n";
        let digest = "f98e28a6".repeat(8);
        for (case, line, framing) in [
            ("good", "Content-Length: 65536", Framing::Length(65536)),
            ("chunked", "Transfer-Encoding: chunked", Framing::Chunked),
        ] {
            let last = format!(
                "\r\nCache-Control: no-store\r\nConnection: close\r\n\
                 X-Zeniba-Request-Id: n01-{case}\r\nX-Zeniba-Request-Count: 1\r\n\
                 X-Zeniba-Body-Sha256: {digest}"
            );
            let lines = [first, line, &last].concat();
            let result = accepts(&head(lines.as_bytes()), framing);
            assert_eq!(
                value(&result, "x-zeniba-body-sha256"),
                Some(digest.as_bytes())
            );
        }
        accepts(
            b"HTTP/1.0 200 OK\r\nContent-Length: 12\r\n\r\n",
            Framing::Length(12),
        );
        refuses(b"HTTP/1.1 200 OK\r\n\r\n", NoFraming);
        let result = run_head(b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\n\r\n");
        assert_eq!(result.state, HeadState::Failed(HeadError::Status(503)));
    }

    // MAX_HEAD in _read_head: the end is found before the size is checked.
    #[test]
    fn head_size_limit() {
        for size in [2047, 2048, 2049] {
            let head = sized(size);
            assert_eq!(head.len(), size);
            accepts(&head, Framing::Length(3));
        }
        let long = HeadState::Failed(HeadError::Protocol(HeadTooLong));
        let result = feed_all(&sized(2050));
        assert_eq!((result.state, result.received), (long, 2049));
        // Without the end of the head.
        let open = [OK, b"X: ", &[b'a'; 3000]].concat();
        for (size, state) in [
            (2047, HeadState::NeedMore),
            (2048, HeadState::NeedMore),
            (2049, long),
        ] {
            let result = feed_all(&open[..size]);
            assert_eq!((result.state, result.received), (state, size));
        }
        // The size wins over a forbidden byte, because only a complete head is
        // judged.
        let result = feed_all(&[b"\x00".as_slice(), &open].concat());
        assert_eq!(result.state, long);
    }

    // test_truncated and _read_head: the caller reports what arrived.
    #[test]
    fn incomplete_heads() {
        let full = head(b"Content-Length: 3\r\nX-A: b");
        let mut parser = HeadParser::new();
        assert_eq!(parser.feed(b""), (0, HeadState::NeedMore));
        for size in 0..full.len() {
            parser.reset();
            assert_eq!(parser.feed(&full[..size]), (size, HeadState::NeedMore));
            assert_eq!((parser.received(), parser.status()), (size, 0));
            assert_eq!(parser.header(b"X-A"), None);
        }
    }

    // Transfer.header
    #[test]
    fn header_lookup() {
        let mut parser = HeadParser::new();
        let data =
            head(b"Content-Length: 3\r\nX-A: first\r\nEmpty: \t \r\nx-a:\t last: one \r\nAB: c");
        parser.feed(&data);
        for name in ["X-A", "x-a"] {
            assert_eq!(
                parser.header(name.as_bytes()),
                Some(b"last: one".as_slice())
            );
        }
        assert_eq!(parser.header(b"EMPTY"), Some(b"".as_slice()));
        for name in ["X-A ", "X", "A", "", "X-A:", "Status"] {
            assert_eq!(parser.header(name.as_bytes()), None);
        }
        // A name is not cut. It can fill the head.
        let name = vec![b'N'; 1900];
        let lines = [&name, b": 1\r\nContent-Length: 3".as_slice()].concat();
        let result = accepts(&head(&lines), Framing::Length(3));
        assert_eq!(result.headers[0].0, name.to_ascii_lowercase());
        // A refused head offers no headers.
        parser.reset();
        parser.feed(&head(b"X-A: b"));
        assert_eq!(parser.header(b"X-A"), None);
    }

    #[test]
    fn details_match_v1() {
        for (index, error) in [
            HeadTooLong,
            ForbiddenByte,
            Version,
            StatusCode,
            HeaderLine,
            TransferEncoding,
            ContentEncoding,
            NoFraming,
            LengthValue,
            LengthConflict,
            LengthWithChunked,
        ]
        .into_iter()
        .enumerate()
        {
            assert_eq!(error as usize, index + 1);
        }
    }
}
