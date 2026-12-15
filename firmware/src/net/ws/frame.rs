// SPDX-License-Identifier: Apache-2.0
//! WebSocket frame reader for the server side: bounded lengths, masking, split
//! reads, fragments, UTF-8 checks across fragments and interleaved control
//! frames. Section numbers refer to RFC 6455. Plan row N70.
//!
//! The caller feeds received bytes in any split to [`FrameReader::read`] and
//! passes the buffer that holds the message under assembly. The length of that
//! buffer is the message size limit.

/// Largest control frame payload (section 5.5).
pub const CONTROL_MAX: usize = 125;

/// Why the connection must fail.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum FrameError {
    /// An RSV bit is set. No extension is ever negotiated.
    ReservedBits,
    /// Opcode 3 to 7 or 11 to 15.
    ReservedOpcode,
    /// A control frame without FIN.
    FragmentedControl,
    /// A control frame that declares more than 125 bytes.
    OversizedControl,
    /// A continuation frame with no message started.
    UnexpectedContinuation,
    /// A text or binary frame before the fragmented message ended.
    UnfinishedMessage,
    /// A frame without a masking key.
    Unmasked,
    /// A 64-bit length with the top bit set.
    LengthTopBit,
    /// A length that fits a shorter encoding.
    LengthNotMinimal,
    /// A close payload of one byte, which cannot hold a code.
    CloseLength,
    /// A close code that must not appear in a close frame.
    CloseCode,
    /// A text message or close reason that is not UTF-8.
    InvalidUtf8,
    /// A message longer than the message buffer.
    TooBig,
}

impl FrameError {
    /// The close code the server sends for this error (section 7.4.1).
    pub const fn close_code(self) -> u16 {
        match self {
            Self::ReservedBits
            | Self::ReservedOpcode
            | Self::FragmentedControl
            | Self::OversizedControl
            | Self::UnexpectedContinuation
            | Self::UnfinishedMessage
            | Self::Unmasked
            | Self::LengthTopBit
            | Self::LengthNotMinimal
            | Self::CloseLength
            | Self::CloseCode => 1002,
            Self::InvalidUtf8 => 1007,
            Self::TooBig => 1009,
        }
    }
}

/// One complete message or control frame, unmasked.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Event<'a> {
    /// A complete text message. The bytes are valid UTF-8.
    Text(&'a [u8]),
    /// A complete binary message.
    Binary(&'a [u8]),
    /// A ping. The pong must carry the same payload.
    Ping(&'a [u8]),
    /// A pong, solicited or not.
    Pong(&'a [u8]),
    /// The peer's close frame. `code` is `None` if the payload was empty.
    Close { code: Option<u16>, reason: &'a str },
}

/// Result of one [`FrameReader::read`] call.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Step<'a> {
    /// Input bytes used. The caller must not pass them again. With an error,
    /// the last used byte is the one that caused it.
    pub consumed: usize,
    /// At most one event, or the error that ended the connection.
    pub result: Result<Option<Event<'a>>, FrameError>,
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum MessageKind {
    Text,
    Binary,
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum FrameKind {
    /// A fragment of the current message, or all of it.
    Data,
    Ping,
    Pong,
    Close,
}

/// What the next input byte is.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Phase {
    /// FIN, RSV and opcode.
    Opcode,
    /// MASK and the 7-bit length.
    Length,
    /// The 16-bit or 64-bit length. `width` is 2 or 8.
    Extended { width: u8, read: u8 },
    /// The masking key.
    Mask { read: u8 },
    /// Payload. At least one byte is left.
    Payload,
    /// A close frame was reported. Later input is dropped.
    Closed,
    /// Every further read returns the same error.
    Failed(FrameError),
}

/// What a completed frame delivers, before it borrows the payload.
enum Done {
    Message(MessageKind, usize),
    Ping,
    Pong,
    Close,
}

/// Incremental reader for the frames one client sends.
#[derive(Debug)]
pub struct FrameReader {
    phase: Phase,
    frame: FrameKind,
    fin: bool,
    /// Declared length while the header is read.
    declared: u64,
    /// Payload bytes of this frame that have not arrived.
    remaining: usize,
    mask: [u8; 4],
    /// Index in `mask` for the next payload byte.
    mask_at: usize,
    /// The message under assembly. `None` between messages.
    message: Option<MessageKind>,
    /// Message bytes stored in the caller's buffer.
    used: usize,
    utf8: Utf8,
    control: [u8; CONTROL_MAX],
    control_used: usize,
}

impl Default for FrameReader {
    fn default() -> Self {
        Self::new()
    }
}

impl FrameReader {
    /// A reader at the first byte after the opening handshake.
    pub const fn new() -> Self {
        Self {
            phase: Phase::Opcode,
            frame: FrameKind::Data,
            fin: false,
            declared: 0,
            remaining: 0,
            mask: [0; 4],
            mask_at: 0,
            message: None,
            used: 0,
            utf8: Utf8::new(),
            control: [0; CONTROL_MAX],
            control_used: 0,
        }
    }

    /// Reads from `input` until one event is complete, an error is found or
    /// the input ends. Call again with the rest while `consumed` is less than
    /// the input length. No event waits for a call without input.
    ///
    /// `message` holds the fragments between calls: pass the same buffer, with
    /// its contents unchanged, until the message is reported. It may be
    /// replaced or reused between messages.
    ///
    /// After an error every call consumes nothing and returns that error.
    /// After a close every call consumes all input and reports nothing.
    pub fn read<'a>(&'a mut self, message: &'a mut [u8], input: &[u8]) -> Step<'a> {
        let (consumed, done) = match self.advance(message, input) {
            (consumed, Ok(done)) => (consumed, done),
            (consumed, Err(error)) => {
                self.phase = Phase::Failed(error);
                return Step {
                    consumed,
                    result: Err(error),
                };
            }
        };
        let control = self.control.get(..self.control_used).unwrap_or_default();
        let result = match done {
            None => Ok(None),
            Some(Done::Ping) => Ok(Some(Event::Ping(control))),
            Some(Done::Pong) => Ok(Some(Event::Pong(control))),
            Some(Done::Close) => parse_close(control).map(Some),
            Some(Done::Message(kind, used)) => match (message.get(..used), kind) {
                (Some(data), MessageKind::Text) => Ok(Some(Event::Text(data))),
                (Some(data), MessageKind::Binary) => Ok(Some(Event::Binary(data))),
                // Only if the caller passed a shorter buffer than before.
                (None, _) => Err(FrameError::TooBig),
            },
        };
        if let Err(error) = result {
            self.phase = Phase::Failed(error);
        }
        Step { consumed, result }
    }

    fn advance(
        &mut self,
        message: &mut [u8],
        input: &[u8],
    ) -> (usize, Result<Option<Done>, FrameError>) {
        let mut at = 0;
        while let Some(rest) = input.get(at..)
            && let Some(&byte) = rest.first()
        {
            let (count, step) = match self.phase {
                Phase::Opcode => (1, self.opcode(byte).map(|()| None)),
                Phase::Length => (1, self.length(byte, message.len()).map(|()| None)),
                Phase::Extended { width, read } => {
                    let step = self.extended(byte, width, read, message.len());
                    (1, step.map(|()| None))
                }
                Phase::Mask { read } => (1, self.masking_key(byte, read)),
                Phase::Payload => self.payload(message, rest),
                Phase::Closed => (rest.len(), Ok(None)),
                Phase::Failed(error) => (0, Err(error)),
            };
            at += count;
            match step {
                Ok(None) => {}
                done => return (at, done),
            }
        }
        match self.phase {
            Phase::Failed(error) => (at, Err(error)),
            _ => (at, Ok(None)),
        }
    }

    /// The first header byte. Starts a message, or checks that one is open.
    fn opcode(&mut self, byte: u8) -> Result<(), FrameError> {
        if byte & 0x70 != 0 {
            return Err(FrameError::ReservedBits);
        }
        self.fin = byte & 0x80 != 0;
        let opcode = byte & 0x0f;
        self.frame = match opcode {
            0x0..=0x2 => FrameKind::Data,
            0x8 => FrameKind::Close,
            0x9 => FrameKind::Ping,
            0xa => FrameKind::Pong,
            _ => return Err(FrameError::ReservedOpcode),
        };
        if self.frame != FrameKind::Data {
            if !self.fin {
                return Err(FrameError::FragmentedControl);
            }
            self.control_used = 0;
        } else if opcode == 0 {
            if self.message.is_none() {
                return Err(FrameError::UnexpectedContinuation);
            }
        } else {
            if self.message.is_some() {
                return Err(FrameError::UnfinishedMessage);
            }
            self.message = Some(if opcode == 1 {
                MessageKind::Text
            } else {
                MessageKind::Binary
            });
            self.used = 0;
            self.utf8 = Utf8::new();
        }
        self.phase = Phase::Length;
        Ok(())
    }

    /// The second header byte.
    fn length(&mut self, byte: u8, limit: usize) -> Result<(), FrameError> {
        if byte & 0x80 == 0 {
            return Err(FrameError::Unmasked);
        }
        let short = byte & 0x7f;
        if self.frame != FrameKind::Data && usize::from(short) > CONTROL_MAX {
            return Err(FrameError::OversizedControl);
        }
        if self.frame == FrameKind::Close && short == 1 {
            return Err(FrameError::CloseLength);
        }
        self.declared = 0;
        match short {
            126 => self.phase = Phase::Extended { width: 2, read: 0 },
            127 => self.phase = Phase::Extended { width: 8, read: 0 },
            _ => {
                self.declared = u64::from(short);
                self.accept_length(limit)?;
            }
        }
        Ok(())
    }

    /// One byte of a 16-bit or 64-bit length, in network order.
    fn extended(&mut self, byte: u8, width: u8, read: u8, limit: usize) -> Result<(), FrameError> {
        if width == 8 && read == 0 && byte & 0x80 != 0 {
            return Err(FrameError::LengthTopBit);
        }
        self.declared = (self.declared << 8) | u64::from(byte);
        let read = read + 1;
        if read < width {
            self.phase = Phase::Extended { width, read };
            return Ok(());
        }
        let longest_shorter = if width == 2 { 125 } else { 0xffff };
        if self.declared <= longest_shorter {
            return Err(FrameError::LengthNotMinimal);
        }
        self.accept_length(limit)
    }

    /// Checks the declared length against the space left in the message, before
    /// any payload byte is read. A length that does not fit `usize` is refused,
    /// never truncated.
    fn accept_length(&mut self, limit: usize) -> Result<(), FrameError> {
        let space = match self.frame {
            FrameKind::Data => limit.saturating_sub(self.used),
            _ => CONTROL_MAX,
        };
        self.remaining = match usize::try_from(self.declared) {
            Ok(length) if length <= space => length,
            _ => return Err(FrameError::TooBig),
        };
        self.phase = Phase::Mask { read: 0 };
        Ok(())
    }

    /// One byte of the masking key. An empty frame ends here.
    fn masking_key(&mut self, byte: u8, read: u8) -> Result<Option<Done>, FrameError> {
        if let Some(slot) = self.mask.get_mut(usize::from(read)) {
            *slot = byte;
        }
        if read < 3 {
            self.phase = Phase::Mask { read: read + 1 };
            return Ok(None);
        }
        self.mask_at = 0;
        if self.remaining == 0 {
            return self.finish_frame();
        }
        self.phase = Phase::Payload;
        Ok(None)
    }

    /// Unmasks and stores as much payload as `input` holds. Returns the bytes
    /// used with the result.
    fn payload(
        &mut self,
        message: &mut [u8],
        input: &[u8],
    ) -> (usize, Result<Option<Done>, FrameError>) {
        let count = self.remaining.min(input.len());
        let (target, used): (&mut [u8], &mut usize) = match self.frame {
            FrameKind::Data => (message, &mut self.used),
            _ => (&mut self.control, &mut self.control_used),
        };
        // The header check reserved this space. It is missing only if the
        // caller passed a shorter buffer than before.
        let Some(target) = target
            .get_mut(*used..)
            .and_then(|space| space.get_mut(..count))
        else {
            return (0, Err(FrameError::TooBig));
        };
        let text = self.frame == FrameKind::Data && self.message == Some(MessageKind::Text);
        for (index, (slot, &masked)) in target.iter_mut().zip(input).enumerate() {
            let byte = masked ^ self.mask[(self.mask_at + index) % 4];
            if text && !self.utf8.push(byte) {
                return (index + 1, Err(FrameError::InvalidUtf8));
            }
            *slot = byte;
        }
        *used += count;
        self.mask_at = (self.mask_at + count) % 4;
        self.remaining -= count;
        if self.remaining == 0 {
            (count, self.finish_frame())
        } else {
            (count, Ok(None))
        }
    }

    /// The frame is complete. Reports it unless more fragments follow.
    fn finish_frame(&mut self) -> Result<Option<Done>, FrameError> {
        self.phase = Phase::Opcode;
        Ok(match self.frame {
            FrameKind::Ping => Some(Done::Ping),
            FrameKind::Pong => Some(Done::Pong),
            FrameKind::Close => {
                self.phase = Phase::Closed;
                Some(Done::Close)
            }
            FrameKind::Data if self.fin => {
                let Some(kind) = self.message.take() else {
                    return Ok(None);
                };
                if kind == MessageKind::Text && !self.utf8.is_complete() {
                    return Err(FrameError::InvalidUtf8);
                }
                Some(Done::Message(kind, self.used))
            }
            FrameKind::Data => None,
        })
    }
}

/// Checks a close payload (section 5.5.1). The header check already refused a
/// payload of one byte.
fn parse_close(payload: &[u8]) -> Result<Event<'_>, FrameError> {
    let (code, reason) = match payload {
        [] => (None, payload),
        [_] => return Err(FrameError::CloseLength),
        [high, low, reason @ ..] => (Some(u16::from_be_bytes([*high, *low])), reason),
    };
    if code.is_some_and(|code| !close_code_allowed(code)) {
        return Err(FrameError::CloseCode);
    }
    match core::str::from_utf8(reason) {
        Ok(reason) => Ok(Event::Close { code, reason }),
        Err(_) => Err(FrameError::InvalidUtf8),
    }
}

/// Whether a close frame may carry `code` (section 7.4). 1004 to 1006 and 1015
/// are reserved. 1012 to 1014 were added to the IANA registry after the RFC.
/// The other codes below 3000 are unassigned.
const fn close_code_allowed(code: u16) -> bool {
    matches!(code, 1000..=1003 | 1007..=1014 | 3000..=4999)
}

/// Incremental UTF-8 validator. It refuses a byte as soon as no continuation
/// could make the sequence valid, so overlong forms, surrogates and values
/// above U+10FFFF fail at their second byte at the latest.
#[derive(Copy, Clone, Debug)]
struct Utf8 {
    /// Continuation bytes the current character still needs.
    needed: u8,
    /// Allowed range of the next continuation byte.
    low: u8,
    high: u8,
}

impl Utf8 {
    const fn new() -> Self {
        Self {
            needed: 0,
            low: 0x80,
            high: 0xbf,
        }
    }

    /// Takes the next byte. Returns false if the text is invalid.
    fn push(&mut self, byte: u8) -> bool {
        if self.needed > 0 {
            if byte < self.low || byte > self.high {
                return false;
            }
            self.needed -= 1;
            self.low = 0x80;
            self.high = 0xbf;
            return true;
        }
        (self.needed, self.low, self.high) = match byte {
            0x00..=0x7f => return true,
            0xc2..=0xdf => (1, 0x80, 0xbf),
            0xe0 => (2, 0xa0, 0xbf),
            0xe1..=0xec | 0xee..=0xef => (2, 0x80, 0xbf),
            0xed => (2, 0x80, 0x9f),
            0xf0 => (3, 0x90, 0xbf),
            0xf1..=0xf3 => (3, 0x80, 0xbf),
            0xf4 => (3, 0x80, 0x8f),
            _ => return false,
        };
        true
    }

    /// True between characters.
    const fn is_complete(&self) -> bool {
        self.needed == 0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FIN: u8 = 0x80;
    const CONT: u8 = 0x0;
    const TEXT: u8 = 0x1;
    const BINARY: u8 = 0x2;
    const CLOSE: u8 = 0x8;
    const PING: u8 = 0x9;
    const PONG: u8 = 0xa;

    /// Message limit of the design's capacity table.
    const LIMIT: usize = 2048;

    #[derive(Clone, Debug, Eq, PartialEq)]
    enum Seen {
        Text(String),
        Binary(Vec<u8>),
        Ping(Vec<u8>),
        Pong(Vec<u8>),
        Close(Option<u16>, String),
    }

    /// Everything a stream produced: the events, the error if any, and the
    /// bytes consumed.
    #[derive(Clone, Debug, Eq, PartialEq)]
    struct Outcome {
        events: Vec<Seen>,
        error: Option<FrameError>,
        consumed: usize,
    }

    /// Feeds the chunks, each until it is consumed or the reader fails.
    fn run<'a>(chunks: impl IntoIterator<Item = &'a [u8]>, limit: usize) -> Outcome {
        let mut reader = FrameReader::new();
        let mut buffer = vec![0xee; limit];
        let mut outcome = Outcome {
            events: Vec::new(),
            error: None,
            consumed: 0,
        };
        for mut chunk in chunks {
            while !chunk.is_empty() {
                let step = reader.read(&mut buffer, chunk);
                assert!(step.consumed <= chunk.len());
                outcome.consumed += step.consumed;
                chunk = &chunk[step.consumed..];
                let event = match step.result {
                    Err(error) => {
                        outcome.error = Some(error);
                        // The reader stays failed, with and without input.
                        for input in [&b"\x89\x80\0\0\0\0"[..], b""] {
                            let again = reader.read(&mut buffer, input);
                            assert_eq!(again.consumed, 0);
                            assert_eq!(again.result, Err(error));
                        }
                        return outcome;
                    }
                    Ok(None) => {
                        assert!(chunk.is_empty(), "stopped early without an event");
                        continue;
                    }
                    Ok(Some(event)) => event,
                };
                outcome.events.push(match event {
                    Event::Text(data) => {
                        Seen::Text(String::from_utf8(data.to_vec()).expect("text is UTF-8"))
                    }
                    Event::Binary(data) => Seen::Binary(data.to_vec()),
                    Event::Ping(data) => Seen::Ping(data.to_vec()),
                    Event::Pong(data) => Seen::Pong(data.to_vec()),
                    Event::Close { code, reason } => Seen::Close(code, reason.to_owned()),
                });
            }
        }
        outcome
    }

    /// Runs the stream whole, one byte at a time and split at every position,
    /// and requires the same outcome each time.
    fn run_all_splits(stream: &[u8], limit: usize) -> Outcome {
        let whole = run([stream], limit);
        assert_eq!(run(stream.chunks(1), limit), whole, "one byte at a time");
        for at in 0..=stream.len() {
            let (head, tail) = stream.split_at(at);
            assert_eq!(run([head, tail], limit), whole, "split at {at}");
        }
        whole
    }

    fn assert_events(stream: &[u8], expected: &[Seen]) {
        let outcome = run_all_splits(stream, LIMIT);
        assert_eq!(outcome.error, None);
        assert_eq!(outcome.events, expected);
        assert_eq!(outcome.consumed, stream.len());
    }

    /// Requires `error` with every byte up to `consumed` used and no event.
    fn assert_error(stream: &[u8], error: FrameError, consumed: usize) {
        let outcome = run_all_splits(stream, LIMIT);
        assert_eq!(outcome.error, Some(error), "{stream:02x?}");
        assert_eq!(outcome.events, []);
        assert_eq!(outcome.consumed, consumed, "{stream:02x?}");
    }

    const KEY: [u8; 4] = [0x37, 0xfa, 0x21, 0x3d];

    /// A masked frame with the shortest length encoding.
    fn frame(first: u8, payload: &[u8]) -> Vec<u8> {
        let mut out = header(first, payload.len() as u64);
        out.extend(KEY);
        out.extend(payload.iter().zip(KEY.iter().cycle()).map(|(b, k)| b ^ k));
        out
    }

    /// The first bytes of a masked frame, up to and without the key.
    fn header(first: u8, length: u64) -> Vec<u8> {
        let mut out = vec![first];
        match length {
            0..=125 => out.push(0x80 | length as u8),
            126..=0xffff => {
                out.push(0x80 | 126);
                out.extend((length as u16).to_be_bytes());
            }
            _ => {
                out.push(0x80 | 127);
                out.extend(length.to_be_bytes());
            }
        }
        out
    }

    fn text(data: &str) -> Seen {
        Seen::Text(data.to_owned())
    }

    fn pattern(length: usize) -> Vec<u8> {
        (0..length).map(|i| (i * 7 + i / 251) as u8).collect()
    }

    #[test]
    fn rfc_examples_from_a_client() {
        let hello = b"\x37\xfa\x21\x3d\x7f\x9f\x4d\x51\x58";
        assert_events(&[&b"\x81\x85"[..], hello].concat(), &[text("Hello")]);
        assert_events(
            &[&b"\x8a\x85"[..], hello].concat(),
            &[Seen::Pong(b"Hello".to_vec())],
        );
        // The other examples are unmasked. A client must mask them.
        assert_error(b"\x81\x05Hello", FrameError::Unmasked, 2);
        assert_error(b"\x01\x03Hel\x80\x02lo", FrameError::Unmasked, 2);
        assert_error(b"\x89\x05Hello", FrameError::Unmasked, 2);
        assert_error(b"\x82\x7e\x01\x00", FrameError::Unmasked, 2);
        assert_error(
            b"\x82\x7f\x00\x00\x00\x00\x00\x01\x00\x00",
            FrameError::Unmasked,
            2,
        );
        // The same payloads, masked.
        assert_events(
            &[frame(TEXT, b"Hel"), frame(FIN | CONT, b"lo")].concat(),
            &[text("Hello")],
        );
        assert_events(
            &frame(FIN | PING, b"Hello"),
            &[Seen::Ping(b"Hello".to_vec())],
        );
        assert_events(
            &frame(FIN | BINARY, &pattern(256)),
            &[Seen::Binary(pattern(256))],
        );
    }

    #[test]
    fn several_messages_and_controls_in_order() {
        let stream = [
            frame(FIN | TEXT, b"one"),
            frame(FIN | TEXT, b""),
            frame(FIN | PING, b""),
            frame(BINARY, b"\xff\x00"),
            frame(FIN | PONG, &pattern(125)),
            frame(CONT, b""),
            frame(FIN | PING, b"p"),
            frame(FIN | CONT, b"\xfe"),
            frame(FIN | BINARY, b""),
            frame(FIN | TEXT, "two \u{20ac}".as_bytes()),
            frame(FIN | CLOSE, b"\x03\xe8bye"),
        ]
        .concat();
        assert_events(
            &stream,
            &[
                text("one"),
                text(""),
                Seen::Ping(vec![]),
                Seen::Pong(pattern(125)),
                Seen::Ping(b"p".to_vec()),
                Seen::Binary(b"\xff\x00\xfe".to_vec()),
                Seen::Binary(vec![]),
                text("two \u{20ac}"),
                Seen::Close(Some(1000), "bye".to_owned()),
            ],
        );
    }

    #[test]
    fn empty_input_changes_nothing() {
        let mut reader = FrameReader::new();
        let mut buffer = [0; 8];
        for byte in frame(FIN | TEXT, b"ab") {
            let idle = reader.read(&mut buffer, &[]);
            assert_eq!((idle.consumed, idle.result), (0, Ok(None)));
            reader.read(&mut buffer, &[byte]).result.unwrap();
        }
        assert_eq!(reader.read(&mut buffer, &[]).result, Ok(None));
    }

    #[test]
    fn length_encodings() {
        for (length, head) in [
            (0, &b"\x82\x80"[..]),
            (125, b"\x82\xfd"),
            (126, b"\x82\xfe\x00\x7e"),
            (65535, b"\x82\xfe\xff\xff"),
            (65536, b"\x82\xff\x00\x00\x00\x00\x00\x01\x00\x00"),
        ] {
            let payload = pattern(length);
            let stream = frame(FIN | BINARY, &payload);
            assert_eq!(&stream[..head.len()], head);
            let expected = Outcome {
                events: vec![Seen::Binary(payload)],
                error: None,
                consumed: stream.len(),
            };
            // The buffer is exactly as long as the message.
            assert_eq!(run([&stream[..]], length), expected);
            assert_eq!(run(stream.chunks(1), length), expected);
            // Every split of a 64 KiB frame takes too long. Split in the
            // header, around the start of the payload and at the end.
            let near_end = stream.len().saturating_sub(6);
            for at in (0..=stream.len()).filter(|&at| at < 24 || at >= near_end) {
                let (head, tail) = stream.split_at(at);
                assert_eq!(run([head, tail], length), expected);
            }
            // One byte less is refused from the header alone.
            if length > 0 {
                let outcome = run_all_splits(head, length - 1);
                assert_eq!(outcome.error, Some(FrameError::TooBig));
                assert_eq!(outcome.consumed, head.len());
            }
        }
    }

    #[test]
    fn length_not_minimal_or_top_bit() {
        for length in [0u16, 1, 125] {
            let mut stream = b"\x82\xfe".to_vec();
            stream.extend(length.to_be_bytes());
            assert_error(&stream, FrameError::LengthNotMinimal, 4);
        }
        for length in [0u64, 125, 126, 65535] {
            let mut stream = b"\x82\xff".to_vec();
            stream.extend(length.to_be_bytes());
            assert_error(&stream, FrameError::LengthNotMinimal, 10);
        }
        for length in [1u64 << 63, u64::MAX] {
            let mut stream = b"\x82\xff".to_vec();
            stream.extend(length.to_be_bytes());
            assert_error(&stream, FrameError::LengthTopBit, 3);
        }
    }

    #[test]
    fn oversize_is_refused_before_payload_is_stored() {
        // The last three need more than 32 bits. Truncated to 32, the first two
        // of them would pass as 5 and 0.
        for length in [
            LIMIT as u64 + 1,
            65535,
            65536,
            (1 << 32) + 5,
            1 << 32,
            (1 << 63) - 1,
        ] {
            let mut stream = header(FIN | BINARY, length);
            let refused_at = stream.len();
            assert_error(&stream, FrameError::TooBig, refused_at);
            stream.extend([0x55; 64]);
            assert_error(&stream, FrameError::TooBig, refused_at);

            let mut reader = FrameReader::new();
            let mut buffer = [0xee; LIMIT];
            let step = reader.read(&mut buffer, &stream);
            assert_eq!(step.result, Err(FrameError::TooBig));
            assert_eq!(buffer, [0xee; LIMIT]);
        }
    }

    #[test]
    fn limit_over_one_frame_and_fragments() {
        let data = pattern(LIMIT + 1);
        let exact = &data[..LIMIT];
        assert_events(&frame(FIN | BINARY, exact), &[Seen::Binary(exact.to_vec())]);
        assert_events(
            &[
                frame(BINARY, &exact[..1000]),
                frame(CONT, &exact[1000..2000]),
                frame(CONT, &[]),
                frame(FIN | PING, &[7; 125]),
                frame(FIN | CONT, &exact[2000..]),
            ]
            .concat(),
            &[Seen::Ping(vec![7; 125]), Seen::Binary(exact.to_vec())],
        );
        // A full buffer still takes an empty last fragment.
        assert_events(
            &[frame(BINARY, exact), frame(FIN | CONT, &[])].concat(),
            &[Seen::Binary(exact.to_vec())],
        );

        assert_error(&frame(FIN | BINARY, &data), FrameError::TooBig, 4);
        let start = [frame(BINARY, &data[..1000]), frame(CONT, &data[1000..2000])].concat();
        let over = [start.clone(), frame(FIN | CONT, &data[2000..])].concat();
        assert_error(&over, FrameError::TooBig, start.len() + 2);
        // The sum does not fit 32 bits, or comes close to the 64-bit top.
        for length in [
            u64::from(u32::MAX),
            u64::from(u32::MAX) - 1999,
            (1 << 63) - 1,
        ] {
            let over = [start.clone(), header(FIN | CONT, length)].concat();
            assert_error(&over, FrameError::TooBig, over.len());
        }
        // The limit is per message.
        assert_events(
            &[frame(FIN | BINARY, exact), frame(FIN | BINARY, exact)].concat(),
            &[Seen::Binary(exact.to_vec()), Seen::Binary(exact.to_vec())],
        );
    }

    #[test]
    fn empty_buffer_takes_only_empty_messages() {
        let outcome = run_all_splits(&frame(FIN | TEXT, b""), 0);
        assert_eq!(outcome.events, [text("")]);
        let outcome = run_all_splits(&frame(FIN | TEXT, b"a"), 0);
        assert_eq!(outcome.error, Some(FrameError::TooBig));
    }

    #[test]
    fn shorter_buffer_during_a_message_is_an_error() {
        let stream = frame(FIN | BINARY, &[1; 8]);
        let mut reader = FrameReader::new();
        assert_eq!(reader.read(&mut [0; 8], &stream[..10]).result, Ok(None));
        assert_eq!(
            reader.read(&mut [0; 2], &stream[10..]).result,
            Err(FrameError::TooBig)
        );

        // At the next fragment, and when an empty one ends the message.
        for last in [&[1][..], &[]] {
            let mut reader = FrameReader::new();
            let start = frame(BINARY, &[1; 8]);
            assert_eq!(reader.read(&mut [0; 8], &start).result, Ok(None));
            assert_eq!(
                reader.read(&mut [0; 2], &frame(FIN | CONT, last)).result,
                Err(FrameError::TooBig)
            );
            assert_eq!(
                reader.read(&mut [0; 8], &start).result,
                Err(FrameError::TooBig)
            );
        }
    }

    #[test]
    fn bad_first_bytes() {
        for rsv in [0x10, 0x20, 0x40, 0x70] {
            for opcode in [CONT, TEXT, BINARY, CLOSE, PING, PONG] {
                assert_error(&[FIN | rsv | opcode, 0x80], FrameError::ReservedBits, 1);
            }
        }
        for opcode in (0x3..=0x7).chain(0xb..=0xf) {
            assert_error(&[FIN | opcode, 0x80], FrameError::ReservedOpcode, 1);
            assert_error(&[opcode, 0x80], FrameError::ReservedOpcode, 1);
        }
        for opcode in [CLOSE, PING, PONG] {
            assert_error(&frame(opcode, b""), FrameError::FragmentedControl, 1);
            for length in [0xfe, 0xff] {
                assert_error(
                    &[FIN | opcode, length, 0, 126],
                    FrameError::OversizedControl,
                    2,
                );
            }
            assert_error(&[FIN | opcode, 0x00], FrameError::Unmasked, 2);
        }
    }

    #[test]
    fn fragment_order() {
        for first in [CONT, FIN | CONT] {
            assert_error(&frame(first, b"a"), FrameError::UnexpectedContinuation, 1);
        }
        for first in [TEXT, BINARY, FIN | TEXT, FIN | BINARY] {
            let start = frame(TEXT, b"a");
            let stream = [start.clone(), frame(first, b"b")].concat();
            assert_error(&stream, FrameError::UnfinishedMessage, start.len() + 1);
        }
        // A finished message does not leave one open.
        let done = [frame(TEXT, b"a"), frame(FIN | CONT, b"b")].concat();
        let outcome = run_all_splits(&[done.clone(), frame(FIN | CONT, b"c")].concat(), LIMIT);
        assert_eq!(outcome.events, [text("ab")]);
        assert_eq!(outcome.error, Some(FrameError::UnexpectedContinuation));
        assert_eq!(outcome.consumed, done.len() + 1);
    }

    #[test]
    fn utf8_split_across_fragments_with_a_ping_between() {
        let data = "a\u{e9}\u{20ac}\u{d7ff}\u{e000}\u{1f600}\u{10ffff}z";
        let bytes = data.as_bytes();
        for at in 0..=bytes.len() {
            let stream = [
                frame(TEXT, &bytes[..at]),
                // Not UTF-8: the ping must not reach the text validator.
                frame(FIN | PING, b"\xff\xe2"),
                frame(FIN | CONT, &bytes[at..]),
            ]
            .concat();
            assert_events(&stream, &[Seen::Ping(b"\xff\xe2".to_vec()), text(data)]);
        }
        // One byte per fragment.
        let mut stream = frame(TEXT, b"");
        for byte in bytes {
            stream.extend(frame(CONT, &[*byte]));
        }
        stream.extend(frame(FIN | CONT, b""));
        assert_events(&stream, &[text(data)]);
    }

    #[test]
    fn invalid_utf8_fails_at_the_first_impossible_byte() {
        // The second number is the count of payload bytes used.
        for (payload, used) in [
            (&b"ab\x80cd"[..], 3),
            (b"\xc0\x80", 1),
            (b"\xc1\xbf", 1),
            (b"\xe0\x9f\xbf", 2),
            (b"\xf0\x8f\xbf\xbf", 2),
            (b"\xed\xa0\x80", 2),
            (b"\xed\xbf\xbf", 2),
            (b"\xf4\x90\x80\x80", 2),
            (b"\xf5\x80\x80\x80", 1),
            (b"\xff", 1),
            (b"\xe2\x82A", 3),
            (b"\xf0\x9f\x98\xf0", 4),
        ] {
            assert_error(
                &frame(FIN | TEXT, payload),
                FrameError::InvalidUtf8,
                6 + used,
            );
            // The error does not wait for the rest of the frame.
            let stream = frame(FIN | TEXT, &[payload, &[b'x'; 50]].concat());
            assert_error(&stream[..6 + used], FrameError::InvalidUtf8, 6 + used);
            // Split across two fragments before the bad byte.
            let start = frame(TEXT, &payload[..used - 1]);
            let stream = [start.clone(), frame(FIN | CONT, &payload[used - 1..])].concat();
            assert_error(&stream, FrameError::InvalidUtf8, start.len() + 7);
            // Binary messages take any bytes.
            assert_events(
                &frame(FIN | BINARY, payload),
                &[Seen::Binary(payload.to_vec())],
            );
        }
    }

    #[test]
    fn incomplete_utf8_at_the_end_of_a_message() {
        for payload in [&b"a\xc3"[..], b"\xe2\x82", b"\xf0\x9f\x98"] {
            let stream = frame(FIN | TEXT, payload);
            assert_error(&stream, FrameError::InvalidUtf8, stream.len());
            let stream = [frame(TEXT, payload), frame(FIN | CONT, b"")].concat();
            assert_error(&stream, FrameError::InvalidUtf8, stream.len());
        }
    }

    /// Compares the validator with `core` after every byte. A prefix is still
    /// possible if `core` accepts it or finds only an unexpected end.
    fn compare_utf8(bytes: &[u8]) {
        let mut validator = Utf8::new();
        for end in 1..=bytes.len() {
            let accepted = validator.push(bytes[end - 1]);
            let (possible, complete) = match core::str::from_utf8(&bytes[..end]) {
                Ok(_) => (true, true),
                Err(error) => (error.error_len().is_none(), false),
            };
            assert_eq!(accepted, possible, "{:02x?}", &bytes[..end]);
            if !accepted {
                return;
            }
            assert_eq!(validator.is_complete(), complete, "{:02x?}", &bytes[..end]);
        }
    }

    #[test]
    fn utf8_matches_core() {
        for character in '\0'..=char::MAX {
            compare_utf8(character.encode_utf8(&mut [0; 4]).as_bytes());
        }
        for pair in 0..=u16::MAX {
            compare_utf8(&pair.to_be_bytes());
        }
        // The ends of every range the validator tells apart.
        let edges = [
            0x00, 0x41, 0x7f, 0x80, 0x8f, 0x90, 0x9f, 0xa0, 0xbf, 0xc0, 0xc1, 0xc2, 0xdf, 0xe0,
            0xe1, 0xec, 0xed, 0xee, 0xef, 0xf0, 0xf1, 0xf3, 0xf4, 0xf5, 0xff,
        ];
        for a in edges {
            for b in edges {
                for c in edges {
                    for d in edges {
                        compare_utf8(&[a, b, c, d, 0x80]);
                    }
                }
            }
        }
    }

    #[test]
    fn close_payloads() {
        assert_events(
            &frame(FIN | CLOSE, b""),
            &[Seen::Close(None, String::new())],
        );
        let reason = "\u{20ac}".repeat(41);
        assert_events(
            &frame(FIN | CLOSE, &[b"\x03\xe9", reason.as_bytes()].concat()),
            &[Seen::Close(Some(1001), reason)],
        );
        assert_error(&frame(FIN | CLOSE, b"\x03"), FrameError::CloseLength, 2);
        for reason in [&b"\xff"[..], b"ok\xe2\x82", b"\xed\xa0\x80"] {
            let stream = frame(FIN | CLOSE, &[b"\x03\xe8", reason].concat());
            assert_error(&stream, FrameError::InvalidUtf8, stream.len());
        }
    }

    #[test]
    fn close_codes() {
        let allowed = |code| {
            [
                1000, 1001, 1002, 1003, 1007, 1008, 1009, 1010, 1011, 1012, 1013, 1014,
            ]
            .contains(&code)
                || (3000..5000).contains(&code)
        };
        for code in 0..=u16::MAX {
            let outcome = run([&frame(FIN | CLOSE, &code.to_be_bytes())[..]], LIMIT);
            if allowed(code) {
                assert_eq!(outcome.events, [Seen::Close(Some(code), String::new())]);
                assert_eq!(outcome.error, None);
            } else {
                assert_eq!(outcome.events, [], "{code}");
                assert_eq!(outcome.error, Some(FrameError::CloseCode), "{code}");
            }
        }
    }

    #[test]
    fn nothing_is_reported_after_a_close() {
        let stream = [
            frame(TEXT, b"unfinished"),
            frame(FIN | CLOSE, b"\x0b\xb8"),
            frame(FIN | PING, b"late"),
            b"\xff\xff\xff".to_vec(),
        ]
        .concat();
        assert_events(&stream, &[Seen::Close(Some(3000), String::new())]);
    }

    #[test]
    fn errors_map_to_close_codes() {
        use FrameError::*;
        for (error, code) in [
            (ReservedBits, 1002),
            (ReservedOpcode, 1002),
            (FragmentedControl, 1002),
            (OversizedControl, 1002),
            (UnexpectedContinuation, 1002),
            (UnfinishedMessage, 1002),
            (Unmasked, 1002),
            (LengthTopBit, 1002),
            (LengthNotMinimal, 1002),
            (CloseLength, 1002),
            (CloseCode, 1002),
            (InvalidUtf8, 1007),
            (TooBig, 1009),
        ] {
            assert_eq!(error.close_code(), code);
        }
    }

    #[test]
    fn damaged_streams_do_not_depend_on_the_split() {
        // A fixed xorshift sequence, so a failure repeats.
        let mut state = 0x2545_f491u32;
        let mut next = move || {
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            state as usize
        };
        let valid = [
            frame(TEXT, "a\u{20ac}".as_bytes()),
            frame(FIN | PING, b"ping"),
            frame(FIN | CONT, "\u{1f600}b".as_bytes()),
            frame(FIN | BINARY, &pattern(130)),
            frame(FIN | CLOSE, b"\x03\xe8done"),
        ]
        .concat();
        for _ in 0..400 {
            let mut stream = valid.clone();
            for _ in 0..1 + next() % 3 {
                let at = next() % stream.len();
                stream[at] = next() as u8;
            }
            run_all_splits(&stream, 160);
        }
    }
}
