// SPDX-License-Identifier: Apache-2.0
//! Legacy HTTP response bodies: Content-Length and chunked framing, the bounded
//! buffer between the network and the owner, and its backpressure. Plan row
//! N38.
//!
//! The contract is `_read_body`, `_read_chunked_body`, `_feed_chunked`, `_push`
//! and `Transfer.readinto` in the V1 service,
//! `experiment/network-service/zeniba_net.py`.
//!
//! # What the caller does
//!
//! 1. After [`HeadState::Complete`](super::head::HeadState::Complete), make a
//!    [`BodyReader`] and feed it the bytes that arrived behind the head. V1
//!    never reads more than the buffer holds, so those bytes fit.
//! 2. Read at most [`BodyReader::want`] bytes and feed them. At 0, do not read:
//!    the bytes stay in TLS and lwIP, and the peer is slowed down. Do not look
//!    for the end of the connection then either. V1 finds it on the next read,
//!    after the owner has made room. Call [`BodyReader::eof`] for it.
//! 3. While [`Ring::is_full`] or after `Complete`, the transfer waits for the
//!    owner. Pause the idle deadline. The overall deadline goes on.
//! 4. **Drain before success.** [`BodyState::Complete`] says that the last byte
//!    is in the ring, not that the transfer succeeded. V1 then closes the
//!    socket and reports `ok`, with [`BodyReader::received`] as the detail, only
//!    once the owner has read everything: [`BodyReader::is_drained`]. Until
//!    then the overall deadline, a lost link or a cancel can still end the
//!    transfer with another code.
//! 5. When a transfer ends for any reason, call [`Ring::clear`]. V1 gives the
//!    owner no bytes after an error, also not those received before it.
//!
//! The module has no lock. The owner may read from the other core, so the
//! caller guards the ring for each call that takes it. The readable event, the
//! count of delivered bytes and the end event belong to the transfer, row N40.
//!
//! # V1 behaviour that looks odd
//!
//! V1 accepts these, although RFC 9112 does not define them:
//! - spaces and tabs between the chunk size and the line end,
//! - any text as chunk extension or trailer field. Both are ignored, and
//!   neither needs a valid form.
//!
//! Also kept: leading zeros in a chunk size, and two details that depend on
//! how the bytes arrive, see [`ChunkError::SizeTooLong`].

use super::head::Framing;

/// Largest single read of body bytes.
pub const READ_STEP: usize = 512;
/// Chunk-size line with its extensions, CRLF excluded.
pub const MAX_CHUNK_LINE: usize = 64;
/// Trailer section behind the last chunk. Every CRLF counts, the one of the
/// final empty line too.
pub const MAX_TRAILER: usize = 512;
/// Decoded size of a chunked body. Content-Length is not held to it.
pub const MAX_CHUNKED_BODY: u64 = 0x3FFF_FFFF;

/// Why V1 ends a chunked body with code `protocol`. The value is the detail V1
/// reports. Details 1 to 11 belong to [`super::head::ProtocolError`].
#[repr(u8)]
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum ChunkError {
    /// The size line has no hex number, a forbidden byte, or ends in a bare LF.
    SizeLine = 12,
    /// The size line is longer than [`MAX_CHUNK_LINE`].
    ///
    /// V1 quirk: a line of 66 bytes or more that ends in a bare LF gives
    /// `SizeLine` if the read that brings byte 66 also brings the LF, and
    /// `SizeTooLong` otherwise. V1 looks for the LF before it checks the length
    /// of an unfinished line.
    SizeTooLong = 13,
    /// No CRLF after the chunk data.
    DataEnd = 14,
    /// The trailer is longer than [`MAX_TRAILER`], has a forbidden byte, or a
    /// line ends in a bare LF.
    Trailer = 15,
    /// This chunk would pass [`MAX_CHUNKED_BODY`]. Decided from its size line.
    TooLarge = 16,
}

/// Why a body failed.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum BodyError {
    /// V1 code `protocol`, with the detail as the value of the variant.
    Protocol(ChunkError),
    /// V1 code `truncated`: the connection ended before the body did. The
    /// detail is [`BodyReader::received`].
    Truncated,
}

/// State of the reader after the bytes fed so far.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum BodyState {
    /// The body is not complete.
    NeedMore,
    /// Every body byte has been put into the ring. Not yet a success, see the
    /// module comment.
    Complete,
    /// The body was refused. The reader takes no more bytes.
    Failed(BodyError),
}

/// Received body bytes that the owner has not read. The storage comes from the
/// caller; V1 allows 256 to 8,192 bytes.
pub struct Ring<'a> {
    buf: &'a mut [u8],
    /// Next byte for the owner, below `buf.len()` unless that is 0.
    head: usize,
    /// Bytes waiting, at most `buf.len()`.
    fill: usize,
}

impl<'a> Ring<'a> {
    pub fn new(buf: &'a mut [u8]) -> Self {
        Self {
            buf,
            head: 0,
            fill: 0,
        }
    }

    /// Bytes waiting for the owner.
    pub fn len(&self) -> usize {
        self.fill
    }

    pub fn is_empty(&self) -> bool {
        self.fill == 0
    }

    pub fn free(&self) -> usize {
        self.buf.len().saturating_sub(self.fill)
    }

    pub fn is_full(&self) -> bool {
        self.free() == 0
    }

    /// Drops the waiting bytes.
    pub fn clear(&mut self) {
        self.head = 0;
        self.fill = 0;
    }

    /// Moves waiting bytes into `out` and returns how many, 0 when none wait.
    pub fn read(&mut self, out: &mut [u8]) -> usize {
        let count = out.len().min(self.fill);
        let out = out.get_mut(..count).unwrap_or_default();
        let (before, from_head) = self.buf.split_at_checked(self.head).unwrap_or_default();
        let first = copy(out, from_head);
        copy(out.get_mut(first..).unwrap_or_default(), before);
        self.head = self.wrap(self.head + count);
        self.fill -= count;
        count
    }

    /// Stores as much of `data` as fits and returns how much.
    fn push(&mut self, data: &[u8]) -> usize {
        let count = data.len().min(self.free());
        let data = data.get(..count).unwrap_or_default();
        let tail = self.wrap(self.head + self.fill);
        let (before, from_tail) = self.buf.split_at_mut_checked(tail).unwrap_or_default();
        let first = copy(from_tail, data);
        copy(before, data.get(first..).unwrap_or_default());
        self.fill += count;
        count
    }

    /// A position below twice the capacity, back in the buffer.
    fn wrap(&self, at: usize) -> usize {
        at.checked_sub(self.buf.len()).unwrap_or(at)
    }
}

/// Copies as much as both sides allow and returns how much.
fn copy(to: &mut [u8], from: &[u8]) -> usize {
    let count = to.len().min(from.len());
    if let (Some(to), Some(from)) = (to.get_mut(..count), from.get(..count)) {
        to.copy_from_slice(from);
    }
    count
}

/// What the next byte is.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Phase {
    /// Body data under Content-Length. `left` bytes follow.
    Length,
    /// Part of a chunk-size line.
    Size,
    /// Chunk data. `left` bytes follow.
    Data,
    /// The CR behind chunk data.
    DataCr,
    /// The LF behind that CR.
    DataLf,
    /// Part of a trailer line.
    Trailer,
}

/// Where the next byte of a chunk-size line belongs.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum SizePart {
    /// The number, so far without a digit.
    Start,
    Digits,
    /// Spaces or tabs behind the number.
    Padding,
    /// Behind the first semicolon.
    Extension,
}

/// The line that is being read, judged byte by byte instead of stored.
#[derive(Copy, Clone)]
struct Line {
    /// Bytes so far, the CR included.
    len: usize,
    /// The last byte was a CR. It is part of the line end only if LF follows.
    cr: bool,
    /// A forbidden byte, or in a size line no valid number. Reported when the
    /// line has ended, as in V1.
    bad: bool,
    part: SizePart,
    /// Chunk size so far. Stops growing above [`MAX_CHUNKED_BODY`].
    size: u64,
}

impl Line {
    const EMPTY: Self = Self {
        len: 0,
        cr: false,
        bad: false,
        part: SizePart::Start,
        size: 0,
    };

    fn add(&mut self, byte: u8, is_size: bool) {
        // A CR with anything but LF behind it is a forbidden byte.
        self.bad |= self.cr;
        self.len += 1;
        self.cr = byte == b'\r';
        if self.cr {
            return;
        }
        self.bad |= !is_text(byte);
        if is_size {
            self.add_to_size(byte);
        }
    }

    fn add_to_size(&mut self, byte: u8) {
        self.part = match (self.part, byte) {
            (SizePart::Extension, _) => SizePart::Extension,
            (SizePart::Digits | SizePart::Padding, b';') => SizePart::Extension,
            (SizePart::Digits | SizePart::Padding, b' ' | b'\t') => SizePart::Padding,
            (SizePart::Start | SizePart::Digits, _) => {
                match char::from(byte).to_digit(16) {
                    Some(digit) => {
                        let size = self.size * 16 + u64::from(digit);
                        self.size = size.min(MAX_CHUNKED_BODY + 1);
                    }
                    None => self.bad = true,
                }
                SizePart::Digits
            }
            (SizePart::Padding, _) => {
                self.bad = true;
                SizePart::Padding
            }
        };
    }
}

/// Finds the end of one body and puts its data into a [`Ring`].
pub struct BodyReader {
    state: BodyState,
    phase: Phase,
    /// Data bytes to come, of the body or of the chunk.
    left: u64,
    received: u64,
    line: Line,
    /// Trailer bytes in complete lines, CRLFs included.
    trailer: usize,
}

impl BodyReader {
    /// Starts a body. One of length 0 is `Complete` at once, without a read.
    pub const fn new(framing: Framing) -> Self {
        let (state, phase, left) = match framing {
            Framing::Length(0) => (BodyState::Complete, Phase::Length, 0),
            Framing::Length(length) => (BodyState::NeedMore, Phase::Length, length),
            Framing::Chunked => (BodyState::NeedMore, Phase::Size, 0),
        };
        Self {
            state,
            phase,
            left,
            received: 0,
            line: Line::EMPTY,
            trailer: 0,
        }
    }

    pub fn state(&self) -> BodyState {
        self.state
    }

    /// Body bytes put into the ring so far, without the chunk framing.
    pub fn received(&self) -> u64 {
        self.received
    }

    /// Whether V1 would report `ok` now: the body is complete and the owner
    /// has read all of it.
    pub fn is_drained(&self, ring: &Ring) -> bool {
        self.state == BodyState::Complete && ring.is_empty()
    }

    /// How many bytes to read next, at most. 0 means do not read: the ring is
    /// full, or the body has ended. With Content-Length it never passes the
    /// end of the body. [`feed`](Self::feed) takes everything that a read of
    /// this size returns, except bytes behind the end of a chunked body.
    pub fn want(&self, ring: &Ring) -> usize {
        if self.state != BodyState::NeedMore {
            return 0;
        }
        let most = ring.free().min(READ_STEP);
        match self.phase {
            Phase::Length => at_most(most, self.left),
            _ => most,
        }
    }

    /// Takes received bytes, puts the body data into `ring` and returns how
    /// many it took, with the new state.
    ///
    /// It stops when the ring is full, also before bytes that are only framing:
    /// V1 does not read then. With `NeedMore` the caller keeps the rest and
    /// feeds it again. With `Complete` the rest lies behind the body, and V1
    /// drops it with the connection. With `Failed` the count has no meaning. A
    /// finished reader takes nothing.
    pub fn feed(&mut self, input: &[u8], ring: &mut Ring) -> (usize, BodyState) {
        let mut rest = input;
        while self.state == BodyState::NeedMore && !rest.is_empty() && !ring.is_full() {
            let taken = match self.phase {
                Phase::Length | Phase::Data => self.take_data(rest, ring),
                Phase::DataCr => self.take_data_end(rest, b'\r', Phase::DataLf),
                Phase::DataLf => self.take_data_end(rest, b'\n', Phase::Size),
                Phase::Size | Phase::Trailer => self.take_line(rest),
            };
            rest = rest.get(taken..).unwrap_or_default();
        }
        (input.len() - rest.len(), self.state)
    }

    /// The peer closed the connection. A body that is not complete fails.
    pub fn eof(&mut self) -> BodyState {
        if self.state == BodyState::NeedMore {
            self.state = BodyState::Failed(BodyError::Truncated);
        }
        self.state
    }

    fn fail(&mut self, error: ChunkError) {
        self.state = BodyState::Failed(BodyError::Protocol(error));
    }

    fn take_data(&mut self, input: &[u8], ring: &mut Ring) -> usize {
        let count = at_most(input.len(), self.left);
        let taken = ring.push(input.get(..count).unwrap_or_default());
        self.received += taken as u64;
        self.left -= taken as u64;
        if self.left == 0 {
            if self.phase == Phase::Length {
                self.state = BodyState::Complete;
            } else {
                self.phase = Phase::DataCr;
            }
        }
        taken
    }

    fn take_data_end(&mut self, input: &[u8], expected: u8, next: Phase) -> usize {
        if input.first() == Some(&expected) {
            self.phase = next;
        } else {
            self.fail(ChunkError::DataEnd);
        }
        1
    }

    /// Takes the input up to the next LF, or all of it.
    fn take_line(&mut self, input: &[u8]) -> usize {
        let is_size = self.phase == Phase::Size;
        let end = input.iter().position(|&b| b == b'\n');
        let part = input.get(..end.unwrap_or(input.len())).unwrap_or_default();
        for &byte in part {
            self.line.add(byte, is_size);
        }
        if end.is_none() {
            // The CR may be in, so a size line may have one byte more.
            if is_size && self.line.len > MAX_CHUNK_LINE + 1 {
                self.fail(ChunkError::SizeTooLong);
            } else if !is_size && self.trailer + self.line.len > MAX_TRAILER {
                self.fail(ChunkError::Trailer);
            }
            return part.len();
        }
        let line = core::mem::replace(&mut self.line, Line::EMPTY);
        let judged = if is_size {
            self.end_size_line(line)
        } else {
            self.end_trailer_line(line)
        };
        if let Err(error) = judged {
            self.fail(error);
        }
        part.len() + 1
    }

    fn end_size_line(&mut self, line: Line) -> Result<(), ChunkError> {
        if !line.cr {
            return Err(ChunkError::SizeLine);
        }
        if line.len > MAX_CHUNK_LINE + 1 {
            return Err(ChunkError::SizeTooLong);
        }
        if line.bad || line.part == SizePart::Start {
            return Err(ChunkError::SizeLine);
        }
        if self.received + line.size > MAX_CHUNKED_BODY {
            return Err(ChunkError::TooLarge);
        }
        self.left = line.size;
        self.phase = if line.size == 0 {
            Phase::Trailer
        } else {
            Phase::Data
        };
        Ok(())
    }

    fn end_trailer_line(&mut self, line: Line) -> Result<(), ChunkError> {
        // The length has the CR already. Add the LF.
        self.trailer += line.len + 1;
        if !line.cr || line.bad || self.trailer > MAX_TRAILER {
            return Err(ChunkError::Trailer);
        }
        if line.len == 1 {
            self.state = BodyState::Complete;
        }
        Ok(())
    }
}

fn at_most(count: usize, limit: u64) -> usize {
    usize::try_from(limit).map_or(count, |limit| count.min(limit))
}

/// Visible ASCII, space or tab.
fn is_text(byte: u8) -> bool {
    matches!(byte, b'\t' | b' '..=b'~')
}

#[cfg(test)]
mod tests {
    use super::BodyError::*;
    use super::ChunkError::*;
    use super::*;

    const MORE: BodyState = BodyState::NeedMore;
    const DONE: BodyState = BodyState::Complete;

    fn failed(error: ChunkError) -> BodyState {
        BodyState::Failed(Protocol(error))
    }

    /// `body` in test_service.py.
    fn data(count: usize) -> Vec<u8> {
        (0..count).map(|i| (i * 7) as u8).collect()
    }

    /// `chunked` in test_service.py: chunk sizes cycle through `sizes`.
    fn chunked(data: &[u8], sizes: &[usize]) -> Vec<u8> {
        let mut out = Vec::new();
        let mut rest = data;
        for &size in sizes.iter().cycle() {
            if rest.is_empty() {
                break;
            }
            let (piece, after) = rest.split_at(size.min(rest.len()));
            out.extend(format!("{:x}\r\n", piece.len()).bytes());
            out.extend(piece);
            out.extend(b"\r\n");
            rest = after;
        }
        out.extend(b"0\r\n\r\n");
        out
    }

    #[derive(Debug, Eq, PartialEq)]
    struct Outcome {
        state: BodyState,
        received: u64,
        /// What the owner read.
        got: Vec<u8>,
        /// Bytes taken from the input, 0 after a failure.
        taken: usize,
    }

    fn drain(ring: &mut Ring, got: &mut Vec<u8>) {
        let mut out = [0; 97];
        loop {
            let count = ring.read(&mut out);
            got.extend(&out[..count]);
            if count == 0 {
                break;
            }
        }
    }

    /// Feeds the pieces. The owner empties the ring each time it is full.
    fn run<'a>(
        framing: Framing,
        capacity: usize,
        pieces: impl IntoIterator<Item = &'a [u8]>,
    ) -> Outcome {
        let mut storage = vec![0; capacity];
        let mut ring = Ring::new(&mut storage);
        let mut reader = BodyReader::new(framing);
        let mut got = Vec::new();
        let mut taken = 0;
        for mut piece in pieces {
            while !piece.is_empty() && reader.state() == MORE {
                let (count, state) = reader.feed(piece, &mut ring);
                assert_eq!(state, reader.state());
                assert!(count == piece.len() || state != MORE || ring.is_full());
                assert!(ring.len() <= capacity);
                taken += count;
                piece = &piece[count..];
                if ring.is_full() {
                    // A full ring takes nothing, whatever comes next.
                    assert_eq!(reader.feed(b"0\r\n\r\n", &mut ring), (0, state));
                    assert_eq!(reader.want(&ring), 0);
                    drain(&mut ring, &mut got);
                }
            }
        }
        drain(&mut ring, &mut got);
        let state = reader.state();
        assert_eq!(reader.is_drained(&ring), state == DONE);
        if state != MORE {
            // A finished reader takes nothing more.
            assert_eq!(reader.want(&ring), 0);
            assert_eq!(reader.feed(b"5\r\n", &mut ring), (0, state));
            assert_eq!(reader.eof(), state);
        }
        assert_eq!(got.len() as u64, reader.received());
        Outcome {
            state,
            received: reader.received(),
            got,
            taken: if matches!(state, BodyState::Failed(_)) {
                0
            } else {
                taken
            },
        }
    }

    /// Feeds `wire` whole, byte by byte and split at every position, each with
    /// a ring of 1 byte, 3 bytes and more than the body. All runs must agree.
    fn feed_all(framing: Framing, wire: &[u8]) -> Outcome {
        let whole = run(framing, 8192, [wire]);
        for capacity in [1, 3, 8192] {
            assert_eq!(run(framing, capacity, [wire]), whole, "ring {capacity}");
            assert_eq!(run(framing, capacity, wire.chunks(1)), whole, "bytes");
            for at in 0..=wire.len() {
                let (first, second) = wire.split_at(at);
                let split = run(framing, capacity, [first, second]);
                assert_eq!(split, whole, "ring {capacity}, split at {at}");
            }
        }
        whole
    }

    #[track_caller]
    fn check(wire: &[u8], state: BodyState, got: &[u8]) -> Outcome {
        let result = feed_all(Framing::Chunked, wire);
        assert_eq!(result.state, state, "{}", wire.escape_ascii());
        assert_eq!(result.got, got, "{}", wire.escape_ascii());
        result
    }

    // test_chunked_one_byte_reads, test_chunked_transfer,
    // test_chunked_digest_matches: the owner gets the bytes unchanged.
    #[test]
    fn chunked_body_at_every_split() {
        let data = data(700);
        let wire = chunked(&data, &[1, 7, 100, 16, 255, 256]);
        let result = check(&wire, DONE, &data);
        assert_eq!((result.received, result.taken), (700, wire.len()));
    }

    #[test]
    fn large_chunks() {
        let data = data(5000);
        let wire = chunked(&data, &[1, 7, 100, 511, 512, 513, 2000]);
        for step in [1, 333, 600, 1500, wire.len()] {
            for capacity in [1, 256, 511, 512, 513, 8192] {
                let result = run(Framing::Chunked, capacity, wire.chunks(step));
                assert_eq!((result.state, &result.got), (DONE, &data));
            }
        }
    }

    // test_good_transfer_ends_once_after_drain. Bytes behind the length stay.
    #[test]
    fn fixed_length() {
        let data = data(300);
        for length in [1, 2, 299, 300] {
            let result = feed_all(Framing::Length(length as u64), &data);
            assert_eq!((result.state, result.taken), (DONE, length));
            assert_eq!(result.got, &data[..length]);
        }
        let result = feed_all(Framing::Length(301), &data);
        assert_eq!((result.state, result.received), (MORE, 300));
    }

    // test_empty_body
    #[test]
    fn empty_bodies() {
        let result = feed_all(Framing::Length(0), b"abc");
        assert_eq!((result.state, result.taken), (DONE, 0));
        check(b"0\r\n\r\n", DONE, b"");
        check(b"000;x\r\n\r\n", DONE, b"");
    }

    // A ten-digit Content-Length does not fit 32 bits. V1 has no limit here.
    #[test]
    fn length_over_32_bits() {
        let mut storage = [0; 600];
        let mut ring = Ring::new(&mut storage);
        let mut reader = BodyReader::new(Framing::Length(9_999_999_999));
        assert_eq!(reader.want(&ring), READ_STEP);
        assert_eq!(reader.feed(b"abc", &mut ring), (3, MORE));
        assert_eq!(reader.left, 9_999_999_996);
        assert_eq!(reader.eof(), BodyState::Failed(Truncated));
    }

    // test_chunked_extensions_ignored
    #[test]
    fn extensions_and_padding() {
        let wire = b"5;name=value\r\n12345\r\n5 ;a\r\n6789a\r\n5\t;a=\"q x\"\r\nbcdef\r\n\
            A\r\n1234567890\r\n000a\r\nabcdefghij\r\n0\r\n\r\n";
        check(wire, DONE, b"123456789abcdef1234567890abcdefghij");
        // Padding without an extension, an empty extension, both letter cases.
        check(b"1 \t \r\na\r\n1;\r\nb\r\n0\r\n\r\n", DONE, b"ab");
        let data = data(0xaf);
        for size in ["aF", "Af", "00af ", "af;;0 g"] {
            let wire = [size.as_bytes(), b"\r\n", &data, b"\r\n0\r\n\r\n"].concat();
            check(&wire, DONE, &data);
        }
    }

    // test_chunked_trailer_accepted. Fields are not checked for their form.
    #[test]
    fn trailer_ignored() {
        check(
            b"3\r\nabc\r\n0\r\nX-Foo: bar\r\nX-Baz: 1\r\n\r\n",
            DONE,
            b"abc",
        );
        check(b"0\r\nno colon\r\n folded\t~\r\n\r\n", DONE, b"");
    }

    // Bytes behind the final empty line are not taken.
    #[test]
    fn bytes_behind_the_end() {
        for tail in [b"".as_slice(), b"x", b"\r\n", b"HTTP/1.1 200 OK\r\n\r\n"] {
            let wire = [b"1\r\na\r\n0\r\n\r\n", tail].concat();
            assert_eq!(check(&wire, DONE, b"a").taken, wire.len() - tail.len());
        }
    }

    // test_chunked_bad_size_lines
    #[test]
    fn bad_size_lines() {
        let cases: [&[u8]; 17] = [
            b"xyz\r\n",
            b"\r\n",
            b"5 5\r\n",
            b"-5\r\n",
            b"0x5\r\n",
            b" 5\r\n",
            b"5\n",
            b"5\x00\r\n",
            b"\n",
            b";a\r\n",
            b" ;a\r\n",
            b"+5\r\n",
            b"5g\r\n",
            b"5\r\r\n",
            b"5\r;a\r\n",
            b"5;\xc3\xa9\r\n",
            b"5;a\x7f\r\n",
        ];
        for bad in cases {
            check(&[bad, b"abc"].concat(), failed(SizeLine), b"");
            // The same after a good chunk.
            let wire = [b"2\r\nhi\r\n", bad, b"abc"].concat();
            check(&wire, failed(SizeLine), b"hi");
        }
        // Not judged before the line has ended.
        assert_eq!(feed_all(Framing::Chunked, b"xyz\x00").state, MORE);
    }

    // Every byte value, as the number, in an extension and in a trailer.
    #[test]
    fn every_byte_value() {
        for byte in 0..=255_u8 {
            let text = matches!(byte, b'\t' | 0x20..=0x7e);
            let state = |good, error| if good { DONE } else { failed(error) };
            let zeros = [b"0", [byte].as_slice(), b"\r\n\r\n"].concat();
            let result = feed_all(Framing::Chunked, &zeros);
            match byte {
                b'0' | b' ' | b'\t' | b';' => assert_eq!(result.state, DONE),
                // The CRLF behind the line is chunk data, then an end is due.
                b'1' => assert_eq!(result.state, failed(DataEnd)),
                b'2'..=b'9' | b'a'..=b'f' | b'A'..=b'F' => assert_eq!(result.state, MORE),
                _ => assert_eq!(result.state, failed(SizeLine), "{byte}"),
            }
            let extension = [b"0;", [byte].as_slice(), b"x\r\n\r\n"].concat();
            check(&extension, state(text, SizeLine), b"");
            let trailer = [b"0\r\nX", [byte].as_slice(), b"x\r\n\r\n"].concat();
            check(&trailer, state(text, Trailer), b"");
        }
    }

    // test_chunked_size_line_limit; 63, 64 and 65 bytes.
    #[test]
    fn size_line_limit() {
        let line = |len: usize| [b"5;".as_slice(), &vec![b'a'; len - 2]].concat();
        for len in [63, 64] {
            let wire = [line(len).as_slice(), b"\r\n12345\r\n0\r\n\r\n"].concat();
            check(&wire, DONE, b"12345");
        }
        check(
            &[line(65).as_slice(), b"\r\n"].concat(),
            failed(SizeTooLong),
            b"",
        );
        // Too long wins over a bad number.
        check(
            &[&[b'x'; 65], b"\r\n".as_slice()].concat(),
            failed(SizeTooLong),
            b"",
        );
        // Without an LF the 66th byte decides.
        assert_eq!(check(&line(65), MORE, b"").taken, 65);
        check(&line(66), failed(SizeTooLong), b"");
        check(&line(200), failed(SizeTooLong), b"");
        check(
            &[&[b'0'; 63], b"5\r\nabcde\r\n0\r\n\r\n".as_slice()].concat(),
            DONE,
            b"abcde",
        );
        // 65 bytes and a bare LF are never long enough for the quirk below.
        check(
            &[line(65).as_slice(), b"\n"].concat(),
            failed(SizeLine),
            b"",
        );
    }

    // The one result that depends on how the bytes arrive. V1 does the same.
    #[test]
    fn long_size_line_with_bare_lf() {
        let wire = [b"5;".as_slice(), &[b'a'; 68], b"\n"].concat();
        for at in 0..=wire.len() {
            let (first, second) = wire.split_at(at);
            let result = run(Framing::Chunked, 256, [first, second]);
            let error = if (66..=70).contains(&at) {
                SizeTooLong
            } else {
                SizeLine
            };
            assert_eq!(result.state, failed(error), "split at {at}");
        }
    }

    // test_chunked_missing_crlf_after_data
    #[test]
    fn data_end() {
        for bad in [b"X\r\n".as_slice(), b"\n0\r\n", b"\rX", b"\r\r\n"] {
            let wire = [b"3\r\nabc", bad, b"0\r\n\r\n"].concat();
            check(&wire, failed(DataEnd), b"abc");
        }
    }

    // test_truncated, test_short_body_never_ok, test_chunked_missing_final_chunk
    #[test]
    fn eof_at_every_position() {
        let wire = b"3;x\r\nabc\r\n2\r\nde\r\n0\r\nX-Foo: a\r\n\r\n";
        let bodies = [
            (Framing::Chunked, wire.as_slice()),
            (Framing::Length(5), b"abcde"),
        ];
        for (framing, wire) in bodies {
            for at in 0..=wire.len() {
                let mut storage = [0; 16];
                let mut ring = Ring::new(&mut storage);
                let mut reader = BodyReader::new(framing);
                reader.feed(&wire[..at], &mut ring);
                let received = reader.received();
                let end = if at == wire.len() {
                    DONE
                } else {
                    BodyState::Failed(Truncated)
                };
                assert_eq!(reader.eof(), end, "end at {at}");
                assert_eq!(reader.state(), end);
                assert_eq!(reader.received(), received);
                assert_eq!(ring.len() as u64, received);
                assert!(!reader.is_drained(&ring));
            }
        }
    }

    // test_chunked_trailer_limit; 511, 512 and 513 bytes with every CRLF.
    #[test]
    fn trailer_limit() {
        // One field, its CRLF and the empty line.
        let one = |size: usize| [vec![b'a'; size - 4], b"\r\n\r\n".to_vec()].concat();
        // The same size in lines of 10 bytes and a shorter one.
        let many = |size: usize| {
            let mut out = b"X: 45678\r\n".repeat((size - 2) / 10 - 1);
            let rest = size - 2 - out.len();
            out.extend(vec![b'a'; rest - 2]);
            out.extend(b"\r\n\r\n");
            out
        };
        for size in [511, 512, 513] {
            for trailer in [one(size), many(size)] {
                assert_eq!(trailer.len(), size);
                let state = if size <= MAX_TRAILER {
                    DONE
                } else {
                    failed(Trailer)
                };
                check(
                    &[b"1\r\na\r\n0\r\n", trailer.as_slice()].concat(),
                    state,
                    b"a",
                );
            }
        }
        // Without an LF the 513th byte decides.
        let open = |count: usize| [b"0\r\nX: \r\n", vec![b'a'; count].as_slice()].concat();
        check(&open(512 - 5), MORE, b"");
        check(&open(513 - 5), failed(Trailer), b"");
        check(b"0\r\nX-Foo: bar\n0\r\n\r\n", failed(Trailer), b"");
        check(b"0\r\n\n", failed(Trailer), b"");
        check(b"0\r\nX\r\r\n\r\n", failed(Trailer), b"");
    }

    // test_chunked_total_limit
    #[test]
    fn decoded_size_limit() {
        check(b"3FFFFFFE\r\n", MORE, b"");
        check(b"3FFFFFFF\r\n", MORE, b"");
        check(b"40000000\r\n", failed(TooLarge), b"");
        // Received bytes count.
        check(b"5\r\nabcde\r\n3FFFFFFA\r\n", MORE, b"abcde");
        check(b"5\r\nabcde\r\n3FFFFFFB\r\n", failed(TooLarge), b"abcde");
        // No wrap: 2^32, 2^64 and the longest number that a line can hold.
        check(b"100000000\r\n", failed(TooLarge), b"");
        check(b"10000000000000000\r\n", failed(TooLarge), b"");
        check(
            &[&[b'f'; 64], b"\r\n".as_slice()].concat(),
            failed(TooLarge),
            b"",
        );
        check(
            &[b"1", [b'0'; 63].as_slice(), b"\r\n"].concat(),
            failed(TooLarge),
            b"",
        );
        // The size is judged after the form of the line.
        check(b"40000000g\r\n", failed(SizeLine), b"");
    }

    // test_backpressure_stops_reading, test_chunked_backpressure,
    // test_ring_wraparound. Reads follow `want`, and the owner is slow.
    #[test]
    fn backpressure() {
        let data = data(3001);
        let fixed = (Framing::Length(3001), data.clone());
        let chunks = (Framing::Chunked, chunked(&data, &[1000, 2000, 500]));
        for (framing, wire) in [fixed, chunks] {
            for (capacity, step) in [(256, 37), (256, 256), (700, 611), (1024, 1)] {
                let mut storage = vec![0; capacity];
                let mut ring = Ring::new(&mut storage);
                let mut reader = BodyReader::new(framing);
                let mut rest = wire.as_slice();
                let mut got: Vec<u8> = Vec::new();
                while !reader.is_drained(&ring) {
                    loop {
                        let want = reader.want(&ring);
                        assert!(want <= READ_STEP && want <= ring.free());
                        if want == 0 {
                            break;
                        }
                        let (read, after) = rest.split_at(want.min(rest.len()));
                        assert!(!read.is_empty());
                        // A read of at most `want` bytes is always taken whole.
                        assert_eq!(reader.feed(read, &mut ring).0, read.len());
                        rest = after;
                    }
                    assert!(ring.is_full() || reader.state() == DONE);
                    let mut out = vec![0; step];
                    let count = ring.read(&mut out);
                    got.extend(&out[..count]);
                }
                assert_eq!(got, data);
                assert!(rest.is_empty());
            }
        }
    }

    // A ring that the data has filled holds back the framing behind it too.
    #[test]
    fn full_ring_holds_the_final_chunk() {
        let mut storage = [0; 3];
        let mut ring = Ring::new(&mut storage);
        let mut reader = BodyReader::new(Framing::Chunked);
        let wire = b"3\r\nabc\r\n0\r\n\r\n";
        assert_eq!(reader.feed(wire, &mut ring), (6, MORE));
        assert_eq!(reader.feed(&wire[6..], &mut ring), (0, MORE));
        assert_eq!(ring.read(&mut [0; 1]), 1);
        assert_eq!(reader.want(&ring), 1);
        assert_eq!(reader.feed(&wire[6..], &mut ring), (7, DONE));
    }

    // test_end_waits_for_drain_and_survives_full_queue, the drain part.
    #[test]
    fn complete_is_not_drained() {
        for (framing, wire) in [
            (Framing::Length(3), b"abc".as_slice()),
            (Framing::Chunked, b"3\r\nabc\r\n0\r\n\r\n"),
        ] {
            let mut storage = [0; 8];
            let mut ring = Ring::new(&mut storage);
            let mut reader = BodyReader::new(framing);
            assert!(!reader.is_drained(&ring), "empty, but not complete");
            assert_eq!(reader.feed(wire, &mut ring).1, DONE);
            assert!(!reader.is_drained(&ring));
            assert_eq!(ring.read(&mut [0; 2]), 2);
            assert!(!reader.is_drained(&ring));
            assert_eq!(ring.read(&mut [0; 2]), 1);
            assert!(reader.is_drained(&ring));
        }
        let ring = Ring::new(&mut []);
        assert!(BodyReader::new(Framing::Length(0)).is_drained(&ring));
    }

    #[test]
    fn ring_edges() {
        let mut storage = [0; 4];
        let mut ring = Ring::new(&mut storage);
        let mut out = [0; 8];
        assert_eq!(ring.read(&mut out), 0);
        assert_eq!(ring.push(b"abcde"), 4);
        assert_eq!(ring.push(b"e"), 0);
        assert_eq!(ring.read(&mut []), 0);
        assert_eq!(ring.read(&mut out[..3]), 3);
        // Wraps in the middle of a write and of a read.
        assert_eq!(ring.push(b"efgh"), 3);
        assert_eq!((ring.len(), ring.free(), ring.is_full()), (4, 0, true));
        assert_eq!(ring.read(&mut out), 4);
        assert_eq!(&out[..4], b"defg");
        ring.push(b"xy");
        ring.clear();
        assert!(ring.is_empty());
        assert_eq!(ring.read(&mut out), 0);
        let mut none = Ring::new(&mut []);
        assert!(none.is_full() && none.is_empty());
        assert_eq!((none.push(b"a"), none.read(&mut out)), (0, 0));
    }

    // docs/network-service.md, "protocol" details.
    #[test]
    fn details_match_v1() {
        let details = [SizeLine, SizeTooLong, DataEnd, Trailer, TooLarge];
        assert_eq!(details.map(|error| error as u8), [12, 13, 14, 15, 16]);
    }
}
