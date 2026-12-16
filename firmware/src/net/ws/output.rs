// SPDX-License-Identifier: Apache-2.0
//! WebSocket output of the server side: unmasked frames, a bounded queue,
//! partial writes, control frame priority and the close handshake with its
//! deadline. Section numbers refer to RFC 6455. Plan row N71.
//!
//! One [`Output`] belongs to one peer. It holds at most one message, one
//! waiting control frame and one control frame on its way out. It writes
//! nothing itself. One write step of the caller:
//!
//! ```text
//! let bytes = output.chunk();          // empty: nothing to send
//! let taken = the bytes the transport accepted, possibly 0
//! output.advance(taken);
//! ```
//!
//! Order: each message is one frame. The next frame is chosen when no frame
//! has started, close before pong before message. A frame starts when the
//! transport accepts its first byte, and nothing is sent inside it. Nothing
//! follows a close frame.
//!
//! Duties of the caller:
//!
//! - Pass each event of [`super::frame::FrameReader`] on: a ping to
//!   [`Output::pong`], a close to [`Output::peer_close`], an error to
//!   [`Output::fail`].
//! - Call [`Output::check`] regularly, also while the transport accepts
//!   nothing. When it reports an end, close the connection.
//! - Limit the time a peer may accept nothing before a close. The deadline here
//!   covers only the close handshake.

use super::super::abi::{STATUS_INVALID, Status};
use super::super::schedule::MAX_INTERVAL_MS;
use super::frame::{CONTROL_MAX, FrameError};

/// Longest header of a message frame. The 64-bit length is never needed.
pub const HEADER_MAX: usize = 4;

/// Longest close reason in bytes. The code takes two bytes of the payload.
pub const REASON_MAX: usize = CONTROL_MAX - 2;

const FIN: u8 = 0x80;
const TEXT: u8 = 0x1;
const BINARY: u8 = 0x2;
const CLOSE: u8 = 0x8;
const PONG: u8 = 0xa;

/// Why a frame was not queued. Nothing changed.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Refused {
    /// The previous message has not left completely.
    Full,
    /// The message, pong payload or close reason is too long.
    TooBig,
    /// A close was requested or received.
    Closing,
    /// A close code that must not be sent.
    CloseCode,
}

/// More bytes reported as written than were offered. Nothing changed.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Overrun;

/// A frame the transport accepted completely.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Sent {
    /// There is room for the next message, unless a close was requested.
    Message,
    Pong,
    Close,
}

/// Why the connection must be closed now.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum End {
    /// The close frame was sent, and the peer's close arrived or is not needed.
    Closed,
    /// The close handshake took too long.
    Expired,
}

/// A complete control frame. The payload length is the second byte.
#[derive(Debug)]
struct Control {
    kind: Sent,
    bytes: [u8; 2 + CONTROL_MAX],
}

impl Control {
    const fn new() -> Self {
        Self {
            kind: Sent::Pong,
            bytes: [0; 2 + CONTROL_MAX],
        }
    }

    /// Builds the frame from two payload parts of at most [`CONTROL_MAX`]
    /// bytes together.
    fn set(&mut self, kind: Sent, first: &[u8], second: &[u8]) -> Result<(), Refused> {
        let length = first.len() + second.len();
        if length > CONTROL_MAX {
            return Err(Refused::TooBig);
        }
        let opcode = if kind == Sent::Close { CLOSE } else { PONG };
        let frame = [FIN | opcode, length as u8];
        let payload = frame.iter().chain(first).chain(second);
        for (slot, &byte) in self.bytes.iter_mut().zip(payload) {
            *slot = byte;
        }
        self.kind = kind;
        Ok(())
    }

    fn frame(&self) -> &[u8] {
        let end = 2 + usize::from(self.bytes[1]);
        self.bytes.get(..end).unwrap_or_default()
    }
}

/// The frame last offered to the transport.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Active {
    None,
    Message,
    Control,
}

/// The close handshake, from the first request or the peer's close.
#[derive(Copy, Clone, Debug)]
struct Closing {
    since: u32,
    /// The close frame left completely.
    sent: bool,
    /// The peer's close has not arrived and is still wanted.
    awaits_peer: bool,
}

/// Output state of one peer.
///
/// `N` is the size of the message buffer, [`HEADER_MAX`] more than the longest
/// message. The buffer is also the transmit staging: frames go from it to the
/// transport without another copy. Control frames use about 260 more bytes.
#[derive(Debug)]
pub struct Output<const N: usize> {
    /// The message frame. Its payload is at [`HEADER_MAX`], and the header
    /// ends there.
    message: [u8; N],
    /// Where the message frame starts and ends. `None` if there is no message.
    queued: Option<(usize, usize)>,
    /// The control frame that waits: the newest pong, or the close.
    waiting: Control,
    has_waiting: bool,
    /// The control frame that was offered.
    control: Control,
    active: Active,
    /// Bytes of the active frame the transport accepted.
    sent: usize,
    close_ms: u32,
    closing: Option<Closing>,
    end: Option<End>,
}

impl<const N: usize> Output<N> {
    /// Longest message in bytes.
    pub const MESSAGE_MAX: usize = N - HEADER_MAX;

    /// An open connection with nothing to send. `close_ms` is the time for the
    /// whole close handshake. Zero, or more than [`MAX_INTERVAL_MS`], gives
    /// `STATUS_INVALID`.
    pub const fn new(close_ms: u32) -> Result<Self, Status> {
        const { assert!(N >= HEADER_MAX && N - HEADER_MAX <= 0xffff) };
        if close_ms == 0 || close_ms > MAX_INTERVAL_MS {
            return Err(STATUS_INVALID);
        }
        Ok(Self {
            message: [0; N],
            queued: None,
            waiting: Control::new(),
            has_waiting: false,
            control: Control::new(),
            active: Active::None,
            sent: 0,
            close_ms,
            closing: None,
            end: None,
        })
    }

    /// Queues a text message, all of it or nothing.
    pub fn send_text(&mut self, text: &str) -> Result<(), Refused> {
        self.send(TEXT, text.as_bytes())
    }

    /// Queues a binary message, all of it or nothing.
    pub fn send_binary(&mut self, data: &[u8]) -> Result<(), Refused> {
        self.send(BINARY, data)
    }

    /// Whether a message of an allowed length would be queued now.
    pub const fn is_writable(&self) -> bool {
        self.closing.is_none() && self.queued.is_none()
    }

    fn send(&mut self, opcode: u8, data: &[u8]) -> Result<(), Refused> {
        if self.closing.is_some() {
            return Err(Refused::Closing);
        }
        // Before `Full`: waiting for room would not help.
        let Some(payload) = self
            .message
            .get(HEADER_MAX..)
            .and_then(|space| space.get(..data.len()))
        else {
            return Err(Refused::TooBig);
        };
        let end = HEADER_MAX + payload.len();
        if self.queued.is_some() {
            return Err(Refused::Full);
        }
        let first = FIN | opcode;
        // `new` limits the buffer, so the length fits 16 bits.
        let [high, low] = (data.len() as u16).to_be_bytes();
        let (start, header) = if data.len() <= 125 {
            (HEADER_MAX - 2, [0, 0, first, low])
        } else {
            (0, [first, 126, high, low])
        };
        for (slot, &byte) in self.message.iter_mut().zip(header.iter().chain(data)) {
            *slot = byte;
        }
        self.queued = Some((start, end));
        Ok(())
    }

    /// Queues the answer to a ping. It replaces a pong that has not started, as
    /// section 5.5.3 allows. A started pong is completed first.
    pub fn pong(&mut self, payload: &[u8]) -> Result<(), Refused> {
        if self.closing.is_some() {
            return Err(Refused::Closing);
        }
        self.waiting.set(Sent::Pong, payload, &[])?;
        self.has_waiting = true;
        Ok(())
    }

    /// Starts the close handshake and its deadline. The close frame goes out
    /// before a message or pong that has not started, and those are dropped. To
    /// deliver a message first, wait for [`Sent::Message`] before this call.
    ///
    /// Only the first close request counts.
    pub fn close(&mut self, code: u16, reason: &str, now: u32) -> Result<(), Refused> {
        if self.closing.is_some() {
            return Err(Refused::Closing);
        }
        if !may_send(code) {
            return Err(Refused::CloseCode);
        }
        self.begin_close(Some(code), reason, true, now)
    }

    /// The peer's close arrived. Unless a close was already requested, answers
    /// with the same code, or with an empty close if there was none. A close
    /// that was requested earlier keeps its code and its deadline.
    ///
    /// Takes every code the frame reader reports.
    pub fn peer_close(&mut self, code: Option<u16>, now: u32) -> Result<(), Refused> {
        // 1010 is for clients only, but a server may echo it.
        if code.is_some_and(|code| !may_send(code) && code != 1010) {
            return Err(Refused::CloseCode);
        }
        self.finish_close(code, now)
    }

    /// The input is invalid. Sends the close code of `error`, unless a close
    /// was already requested. The connection ends when the close frame has
    /// left, since nothing more can be read from the peer.
    pub fn fail(&mut self, error: FrameError, now: u32) -> Result<(), Refused> {
        self.finish_close(Some(error.close_code()), now)
    }

    fn finish_close(&mut self, code: Option<u16>, now: u32) -> Result<(), Refused> {
        if let Some(closing) = &mut self.closing {
            closing.awaits_peer = false;
            return Ok(());
        }
        self.begin_close(code, "", false, now)
    }

    fn begin_close(
        &mut self,
        code: Option<u16>,
        reason: &str,
        awaits_peer: bool,
        now: u32,
    ) -> Result<(), Refused> {
        let code = code.map(u16::to_be_bytes);
        let code = code.as_ref().map_or(&[][..], |code| &code[..]);
        self.waiting.set(Sent::Close, code, reason.as_bytes())?;
        self.has_waiting = true;
        self.closing = Some(Closing {
            since: now,
            sent: false,
            awaits_peer,
        });
        Ok(())
    }

    /// The bytes to send next: the rest of the started frame, or the whole next
    /// frame. Empty if there is nothing to send or the connection ended.
    ///
    /// The caller may offer any part from the start to the transport. Frames
    /// may be queued between this call and [`Output::advance`]. If the
    /// transport accepts nothing, the next call may return a more urgent frame.
    pub fn chunk(&mut self) -> &[u8] {
        if self.end.is_some() {
            return &[];
        }
        if self.sent == 0 {
            if self.has_waiting {
                core::mem::swap(&mut self.control, &mut self.waiting);
                self.has_waiting = false;
                self.active = Active::Control;
                if self.control.kind == Sent::Close {
                    self.queued = None;
                }
            } else if self.active == Active::None && self.queued.is_some() {
                self.active = Active::Message;
            }
        }
        self.frame().get(self.sent..).unwrap_or_default()
    }

    /// The whole active frame.
    fn frame(&self) -> &[u8] {
        match (self.active, self.queued) {
            (Active::Control, _) => self.control.frame(),
            (Active::Message, Some((start, end))) => {
                self.message.get(start..end).unwrap_or_default()
            }
            _ => &[],
        }
    }

    /// The transport accepted the first `count` bytes of the last chunk. Zero
    /// is allowed. Reports the frame this completed.
    pub fn advance(&mut self, count: usize) -> Result<Option<Sent>, Overrun> {
        let left = self.frame().len() - self.sent;
        if count > left {
            return Err(Overrun);
        }
        if count < left || count == 0 {
            self.sent += count;
            return Ok(None);
        }
        let done = if self.active == Active::Control {
            self.control.kind
        } else {
            self.queued = None;
            Sent::Message
        };
        self.active = Active::None;
        self.sent = 0;
        if done == Sent::Close
            && let Some(closing) = &mut self.closing
        {
            closing.sent = true;
        }
        Ok(Some(done))
    }

    /// Whether the connection must be closed. The result stays. A handshake
    /// that completed counts as closed even if this call comes late.
    ///
    /// `now` is in wrapping monotonic milliseconds. The deadline counts as
    /// passed from its exact time until 2^31 ms later, so call this more often
    /// than that.
    pub const fn check(&mut self, now: u32) -> Option<End> {
        if self.end.is_none()
            && let Some(closing) = self.closing
        {
            let deadline = closing.since.wrapping_add(self.close_ms);
            if closing.sent && !closing.awaits_peer {
                self.end = Some(End::Closed);
            } else if now.wrapping_sub(deadline) as i32 >= 0 {
                self.end = Some(End::Expired);
            }
        }
        self.end
    }
}

/// Whether a server may start a close with `code` (section 7.4 and the IANA
/// registry). 1004 to 1006 and 1015 are reserved, and 1010 is for clients.
const fn may_send(code: u16) -> bool {
    matches!(code, 1000..=1003 | 1007..=1009 | 1011..=1014 | 3000..=4999)
}

#[cfg(test)]
mod tests {
    use super::super::frame::{Event, FrameReader};
    use super::*;

    /// The message limit of the design's capacity table.
    const LIMIT: usize = 2048;
    const CLOSE_MS: u32 = 1000;
    type Peer = Output<{ LIMIT + HEADER_MAX }>;

    /// Opcode and payload of one frame.
    type Frame = (u8, Vec<u8>);

    fn peer() -> Peer {
        Peer::new(CLOSE_MS).unwrap()
    }

    /// Decodes whole unmasked server frames. Requires FIN, no RSV bit, no mask,
    /// the shortest length and no rest.
    fn decode(mut wire: &[u8]) -> Vec<Frame> {
        let mut frames = Vec::new();
        while let [first, second, rest @ ..] = wire {
            assert_eq!(first & 0xf0, 0x80, "FIN without RSV");
            assert_eq!(second & 0x80, 0, "server frames are unmasked");
            let (length, rest) = match second {
                127 => panic!("64-bit length"),
                126 => {
                    let length = usize::from(rest[0]) << 8 | usize::from(rest[1]);
                    assert!(length > 125, "length is not minimal");
                    (length, &rest[2..])
                }
                _ => (usize::from(*second), rest),
            };
            let opcode = first & 0x0f;
            assert!(opcode < 8 || length <= 125, "long control frame");
            let (payload, rest) = rest.split_at(length);
            frames.push((opcode, payload.to_vec()));
            wire = rest;
        }
        assert!(wire.is_empty(), "incomplete header");
        frames
    }

    /// Offers one chunk and accepts at most `most` bytes of it.
    fn write<const N: usize>(
        output: &mut Output<N>,
        most: usize,
        wire: &mut Vec<u8>,
    ) -> Option<Sent> {
        let bytes = output.chunk();
        let taken = bytes.len().min(most);
        wire.extend(&bytes[..taken]);
        output.advance(taken).unwrap()
    }

    /// Writes in steps of `step` bytes until nothing is left.
    fn drain_into<const N: usize>(output: &mut Output<N>, step: usize, wire: &mut Vec<u8>) {
        while !output.chunk().is_empty() {
            write(output, step, wire);
        }
    }

    fn drain<const N: usize>(output: &mut Output<N>) -> Vec<Frame> {
        let mut wire = Vec::new();
        drain_into(output, usize::MAX, &mut wire);
        decode(&wire)
    }

    fn close_frame(code: u16, reason: &str) -> Frame {
        let mut payload = code.to_be_bytes().to_vec();
        payload.extend(reason.as_bytes());
        (CLOSE, payload)
    }

    #[test]
    fn rfc_examples_from_a_server() {
        // Section 5.7.
        let mut output = peer();
        output.send_text("Hello").unwrap();
        assert_eq!(output.chunk(), b"\x81\x05Hello");
        output.advance(7).unwrap();
        output.pong(b"Hello").unwrap();
        assert_eq!(output.chunk(), b"\x8a\x05Hello");
        output.advance(7).unwrap();
        output.send_binary(&[7; 256]).unwrap();
        assert_eq!(output.chunk()[..4], [0x82, 0x7e, 0x01, 0x00]);
        assert_eq!(output.chunk().len(), 260);
    }

    #[test]
    fn lengths_around_each_header_and_the_limit() {
        for length in [0, 1, 124, 125, 126, 127, 255, 256, LIMIT - 1, LIMIT] {
            let data: Vec<u8> = (0..length).map(|at| at as u8).collect();
            let mut output = peer();
            output.send_binary(&data).unwrap();
            assert_eq!(drain(&mut output), [(BINARY, data)]);
            let text = "x".repeat(length);
            output.send_text(&text).unwrap();
            assert_eq!(drain(&mut output), [(TEXT, text.into_bytes())]);
        }
        let mut output = peer();
        assert_eq!(output.send_binary(&[0; LIMIT + 1]), Err(Refused::TooBig));
        assert!(output.is_writable());
        assert_eq!(output.chunk(), b"");
    }

    #[test]
    fn smallest_and_largest_buffer() {
        let mut output = Output::<HEADER_MAX>::new(1).unwrap();
        assert_eq!(Output::<HEADER_MAX>::MESSAGE_MAX, 0);
        assert_eq!(output.send_text("a"), Err(Refused::TooBig));
        output.send_text("").unwrap();
        assert_eq!(drain(&mut output), [(TEXT, vec![])]);

        let mut output = Output::<{ 0xffff + HEADER_MAX }>::new(1).unwrap();
        assert_eq!(output.send_binary(&[1; 0x10000]), Err(Refused::TooBig));
        output.send_binary(&[1; 0xffff]).unwrap();
        assert_eq!(drain(&mut output), [(BINARY, vec![1; 0xffff])]);
    }

    #[test]
    fn size_is_bounded() {
        assert!(size_of::<Peer>() <= LIMIT + HEADER_MAX + 320);
    }

    #[test]
    fn queue_holds_one_message_until_its_last_byte() {
        let mut output = peer();
        let mut wire = Vec::new();
        output.send_text("one").unwrap();
        assert!(!output.is_writable());
        for _ in 0..4 {
            assert_eq!(output.send_text("two"), Err(Refused::Full));
            // Too long stays too long, however much room there is.
            assert_eq!(output.send_binary(&[0; LIMIT + 1]), Err(Refused::TooBig));
            assert_eq!(write(&mut output, 1, &mut wire), None);
        }
        assert_eq!(write(&mut output, 1, &mut wire), Some(Sent::Message));
        assert!(output.is_writable());
        output.send_text("two").unwrap();
        drain_into(&mut output, 512, &mut wire);
        assert_eq!(
            decode(&wire),
            [(TEXT, b"one".into()), (TEXT, b"two".into())]
        );
    }

    #[test]
    fn every_split_gives_the_same_bytes() {
        let build = || {
            let mut output = peer();
            output.send_binary(&[0x5a; 130]).unwrap();
            output
        };
        let whole = build().chunk().to_vec();
        for step in 1..=whole.len() {
            let mut wire = Vec::new();
            drain_into(&mut build(), step, &mut wire);
            assert_eq!(wire, whole, "steps of {step}");
        }
        for at in 0..=whole.len() {
            let mut output = build();
            let mut wire = Vec::new();
            write(&mut output, at, &mut wire);
            // Zero writes change nothing.
            assert_eq!(write(&mut output, 0, &mut wire), None);
            assert_eq!(output.chunk(), &whole[at..]);
            drain_into(&mut output, usize::MAX, &mut wire);
            assert_eq!(wire, whole, "split at {at}");
        }
    }

    #[test]
    fn overrun_is_refused_without_change() {
        let mut output = peer();
        assert_eq!(output.advance(0), Ok(None));
        assert_eq!(output.advance(1), Err(Overrun));
        output.send_text("ab").unwrap();
        // Nothing was offered yet.
        assert_eq!(output.advance(1), Err(Overrun));
        assert_eq!(output.chunk().len(), 4);
        assert_eq!(output.advance(5), Err(Overrun));
        assert_eq!(output.advance(1), Ok(None));
        assert_eq!(output.advance(usize::MAX), Err(Overrun));
        assert_eq!(output.chunk(), b"\x02ab");
        assert_eq!(output.advance(3), Ok(Some(Sent::Message)));
        assert_eq!(output.advance(1), Err(Overrun));
    }

    /// A pong and a close requested after `at` bytes of a message: the frame is
    /// completed if it has started, and the control frame follows at once.
    #[test]
    fn control_frames_wait_only_for_a_started_frame() {
        let length = 2 + 5;
        for at in 0..=length {
            for close in [false, true] {
                let mut output = peer();
                let mut wire = Vec::new();
                output.send_text("Hello").unwrap();
                write(&mut output, at, &mut wire);
                let control = if close {
                    output.close(1000, "", 0).unwrap();
                    close_frame(1000, "")
                } else {
                    output.pong(b"p").unwrap();
                    (PONG, b"p".to_vec())
                };
                drain_into(&mut output, 1, &mut wire);
                let message = (TEXT, b"Hello".to_vec());
                let expected = match (at, close) {
                    (0, true) => vec![control],
                    (0, false) => vec![control, message],
                    _ => vec![message, control],
                };
                assert_eq!(decode(&wire), expected, "after {at} bytes");
            }
        }
    }

    #[test]
    fn newest_ping_replaces_a_waiting_pong() {
        // Not offered yet.
        let mut output = peer();
        output.pong(b"old one").unwrap();
        output.pong(b"new").unwrap();
        assert_eq!(drain(&mut output), [(PONG, b"new".into())]);
        // Offered, but nothing was accepted.
        output.pong(b"old one").unwrap();
        assert_eq!(write(&mut output, 0, &mut Vec::new()), None);
        output.pong(b"new").unwrap();
        assert_eq!(drain(&mut output), [(PONG, b"new".into())]);
        // Started: it is completed, then only the newest follows.
        let mut wire = Vec::new();
        output.pong(b"old one").unwrap();
        write(&mut output, 1, &mut wire);
        output.pong(b"skipped").unwrap();
        output.pong(b"new").unwrap();
        assert_eq!(write(&mut output, 99, &mut wire), Some(Sent::Pong));
        drain_into(&mut output, 99, &mut wire);
        assert_eq!(
            decode(&wire),
            [(PONG, b"old one".into()), (PONG, b"new".into())]
        );
    }

    #[test]
    fn pong_during_an_offer_does_not_change_the_offered_bytes() {
        let mut output = peer();
        output.pong(b"old").unwrap();
        let offered = output.chunk().to_vec();
        output.pong(b"newer").unwrap();
        // The transport took a part of what it was offered before.
        output.advance(2).unwrap();
        let mut wire = offered[..2].to_vec();
        drain_into(&mut output, 99, &mut wire);
        assert_eq!(
            decode(&wire),
            [(PONG, b"old".into()), (PONG, b"newer".into())]
        );
    }

    #[test]
    fn close_during_an_offer_does_not_change_the_offered_bytes() {
        let mut output = peer();
        output.send_text("data").unwrap();
        let offered = output.chunk().to_vec();
        output.close(1001, "", 0).unwrap();
        output.advance(2).unwrap();
        let mut wire = offered[..2].to_vec();
        drain_into(&mut output, 99, &mut wire);
        assert_eq!(
            decode(&wire),
            [(TEXT, b"data".into()), close_frame(1001, "")]
        );
    }

    #[test]
    fn pong_payload_limit() {
        for length in [0, 1, 124, 125] {
            let mut output = peer();
            output.pong(&vec![9; length]).unwrap();
            assert_eq!(drain(&mut output), [(PONG, vec![9; length])]);
        }
        let mut output = peer();
        output.pong(b"kept").unwrap();
        assert_eq!(output.pong(&[9; 126]), Err(Refused::TooBig));
        assert_eq!(drain(&mut output), [(PONG, b"kept".into())]);
    }

    #[test]
    fn close_drops_a_waiting_pong_and_message() {
        let mut output = peer();
        output.send_text("dropped").unwrap();
        output.pong(b"dropped").unwrap();
        output.close(1001, "bye", 0).unwrap();
        assert!(!output.is_writable());
        assert_eq!(output.send_text("x"), Err(Refused::Closing));
        assert_eq!(output.pong(b"x"), Err(Refused::Closing));
        assert_eq!(drain(&mut output), [close_frame(1001, "bye")]);
        // Nothing follows a close frame.
        assert!(!output.is_writable());
        assert_eq!(output.send_text("x"), Err(Refused::Closing));
        assert_eq!(output.pong(b"x"), Err(Refused::Closing));
        assert_eq!(output.close(1000, "", 0), Err(Refused::Closing));
        assert_eq!(output.chunk(), b"");
    }

    #[test]
    fn close_drops_a_pong_that_was_offered_but_not_started() {
        let mut output = peer();
        output.pong(b"dropped").unwrap();
        write(&mut output, 0, &mut Vec::new());
        output.close(1000, "", 0).unwrap();
        assert_eq!(drain(&mut output), [close_frame(1000, "")]);
    }

    #[test]
    fn close_reason_limit() {
        let mut output = peer();
        let longest = "é".repeat(61) + "x";
        assert_eq!(longest.len(), REASON_MAX);
        assert_eq!(
            output.close(1000, &(longest.clone() + "x"), 0),
            Err(Refused::TooBig)
        );
        assert!(output.is_writable());
        assert_eq!(output.check(CLOSE_MS), None);
        output.close(1000, &longest, 0).unwrap();
        assert_eq!(drain(&mut output), [close_frame(1000, &longest)]);
    }

    /// Whether the reader of row N70 accepts a close frame with this code.
    fn reader_accepts(code: u16) -> bool {
        let [high, low] = code.to_be_bytes();
        let mut reader = FrameReader::new();
        let step = reader.read(&mut [], &[0x88, 0x82, 0, 0, 0, 0, high, low]);
        matches!(step.result, Ok(Some(Event::Close { code: Some(read), .. })) if read == code)
    }

    #[test]
    fn close_codes() {
        for code in 0..=u16::MAX {
            let mut output = peer();
            let allowed = reader_accepts(code) && code != 1010;
            let expected = if allowed {
                Ok(())
            } else {
                Err(Refused::CloseCode)
            };
            assert_eq!(output.close(code, "", 0), expected, "{code}");
            assert_eq!(output.is_writable(), !allowed);

            let mut output = peer();
            if reader_accepts(code) {
                output.peer_close(Some(code), 0).unwrap();
                assert_eq!(drain(&mut output), [close_frame(code, "")]);
                assert_eq!(output.check(0), Some(End::Closed));
            } else {
                assert_eq!(
                    output.peer_close(Some(code), 0),
                    Err(Refused::CloseCode),
                    "{code}"
                );
                assert!(output.is_writable());
            }
        }
    }

    #[test]
    fn close_without_a_code_is_answered_without_one() {
        let mut output = peer();
        output.peer_close(None, 0).unwrap();
        assert_eq!(drain(&mut output), [(CLOSE, vec![])]);
        assert_eq!(output.check(0), Some(End::Closed));
    }

    #[test]
    fn reader_errors_send_their_code_and_do_not_wait() {
        for (error, code) in [
            (FrameError::Unmasked, 1002),
            (FrameError::InvalidUtf8, 1007),
            (FrameError::TooBig, 1009),
        ] {
            let mut output = peer();
            output.send_text("dropped").unwrap();
            output.fail(error, 0).unwrap();
            assert_eq!(output.check(0), None);
            assert_eq!(drain(&mut output), [close_frame(code, "")]);
            assert_eq!(output.check(0), Some(End::Closed));
        }
    }

    #[test]
    fn own_close_waits_for_the_peer() {
        let mut output = peer();
        output.close(1000, "", 0).unwrap();
        assert_eq!(drain(&mut output), [close_frame(1000, "")]);
        assert_eq!(output.check(10), None);
        output.peer_close(Some(1000), 10).unwrap();
        // No second close frame.
        assert_eq!(output.chunk(), b"");
        assert_eq!(output.check(10), Some(End::Closed));
    }

    #[test]
    fn first_close_wins_when_both_sides_close() {
        for fails in [false, true] {
            let mut output = peer();
            let mut wire = Vec::new();
            output.close(1001, "mine", 0).unwrap();
            write(&mut output, 3, &mut wire);
            if fails {
                output.fail(FrameError::Unmasked, 5).unwrap();
            } else {
                output.peer_close(Some(4000), 5).unwrap();
            }
            // The close frame still has to leave.
            assert_eq!(output.check(5), None);
            drain_into(&mut output, 1, &mut wire);
            assert_eq!(decode(&wire), [close_frame(1001, "mine")]);
            assert_eq!(output.check(5), Some(End::Closed));
        }
    }

    const STARTS: [u32; 4] = [0, 12_345, i32::MAX as u32 - 10, u32::MAX - 10];

    #[test]
    fn deadline_passes_exactly_at_its_time() {
        for start in STARTS {
            // Stalled before, inside and after the close frame, or inside a
            // message that has started.
            for written in [0, 1, 4] {
                for message in [false, true] {
                    let mut output = peer();
                    if message {
                        output.send_text("a long message").unwrap();
                        write(&mut output, 1, &mut Vec::new());
                    }
                    output.close(1000, "", start).unwrap();
                    write(&mut output, written, &mut Vec::new());
                    assert_eq!(output.check(start.wrapping_sub(1)), None);
                    assert_eq!(output.check(start), None);
                    let at = start.wrapping_add(CLOSE_MS);
                    assert_eq!(output.check(at.wrapping_sub(1)), None);
                    assert_eq!(output.check(at), Some(End::Expired));
                    // The result stays, and nothing more is offered.
                    assert_eq!(output.chunk(), b"");
                    output.peer_close(None, at).unwrap();
                    assert_eq!(output.check(start), Some(End::Expired));
                }
            }
        }
    }

    #[test]
    fn peer_close_does_not_extend_the_deadline() {
        let mut output = peer();
        output.close(1000, "", 0).unwrap();
        output.peer_close(Some(1000), CLOSE_MS - 1).unwrap();
        assert_eq!(output.close(1000, "", 900), Err(Refused::Closing));
        assert_eq!(output.check(CLOSE_MS - 1), None);
        assert_eq!(output.check(CLOSE_MS), Some(End::Expired));
    }

    #[test]
    fn answer_to_a_peer_close_has_the_deadline() {
        let mut output = peer();
        output.peer_close(Some(1000), 50).unwrap();
        write(&mut output, 3, &mut Vec::new());
        assert_eq!(output.check(49 + CLOSE_MS), None);
        assert_eq!(output.check(50 + CLOSE_MS), Some(End::Expired));
    }

    #[test]
    fn completed_handshake_is_not_expired_by_a_late_check() {
        let mut output = peer();
        output.peer_close(None, 0).unwrap();
        drain(&mut output);
        assert_eq!(output.check(CLOSE_MS * 2), Some(End::Closed));
        assert_eq!(output.check(CLOSE_MS * 3), Some(End::Closed));
    }

    #[test]
    fn open_connection_has_no_deadline() {
        let mut output = peer();
        output.send_text("stalled").unwrap();
        for now in STARTS {
            assert_eq!(output.check(now), None);
        }
        assert_eq!(drain(&mut output), [(TEXT, b"stalled".into())]);
    }

    #[test]
    fn close_time_limits() {
        for close_ms in [0, MAX_INTERVAL_MS + 1, u32::MAX] {
            assert_eq!(Peer::new(close_ms).err(), Some(STATUS_INVALID));
        }
        for close_ms in [1, MAX_INTERVAL_MS] {
            let mut output = Peer::new(close_ms).unwrap();
            output.close(1000, "", 7).unwrap();
            assert_eq!(output.check(6 + close_ms), None);
            assert_eq!(output.check(7 + close_ms), Some(End::Expired));
        }
    }
}
