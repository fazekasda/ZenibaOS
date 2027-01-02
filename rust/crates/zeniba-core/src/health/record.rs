//! The crash record: its bytes, its checksum and how a fault is named.
//!
//! The badge writes it in a fault or panic handler and reads it at the next
//! start. Both ends may see broken bytes, so decoding checks everything.

use core::fmt;

/// Size of an encoded record.
pub const RECORD_BYTES: usize = 128;
/// Longest panic text that is kept.
pub const TEXT_BYTES: usize = 80;
/// Longest end of a source path that is kept, so that the message fits too.
const PATH_BYTES: usize = 40;

/// "ZCR1".
const MAGIC: u32 = 0x3152_435a;

// Offsets. The checksum covers all bytes before it.
const AT_MAGIC: usize = 0;
const AT_SEQUENCE: usize = 4;
const AT_REASON: usize = 8;
const AT_EXCEPTION: usize = 9;
const AT_CORE: usize = 10;
const AT_TEXT_LEN: usize = 11;
const AT_PC: usize = 12;
const AT_LR: usize = 16;
const AT_CFSR: usize = 20;
const AT_HFSR: usize = 24;
const AT_ADDRESS: usize = 28;
const AT_LINE: usize = 32;
const AT_UPTIME: usize = 36;
const AT_TEXT: usize = 44;
const AT_CHECKSUM: usize = AT_TEXT + TEXT_BYTES;
const _: () = assert!(AT_CHECKSUM + 4 == RECORD_BYTES);

// Bits of the Configurable Fault Status Register, Armv8-M.
/// The memory fault address register holds the address.
pub const CFSR_MMARVALID: u32 = 1 << 7;
/// Stacking the exception frame failed with a memory fault.
pub const CFSR_MSTKERR: u32 = 1 << 4;
/// Stacking the exception frame failed with a bus fault.
pub const CFSR_STKERR: u32 = 1 << 12;
/// The bus fault address register holds the address.
pub const CFSR_BFARVALID: u32 = 1 << 15;
/// The stack pointer went below the stack limit.
pub const CFSR_STKOF: u32 = 1 << 20;

/// Why the system stopped.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Reason {
    Panic = 1,
    HardFault = 2,
    MemoryFault = 3,
    BusFault = 4,
    UsageFault = 5,
    SecureFault = 6,
    StackOverflow = 7,
    /// An exception or interrupt that nothing handles.
    Unexpected = 8,
    /// A party did not beat in time. The text names the silent ones.
    Stall = 9,
    /// The watchdog timer ran out, so nothing could write a record.
    Watchdog = 10,
    /// A task has taken no message for so long that the queue to it is full.
    Stuck = 11,
}

impl Reason {
    const fn from_byte(byte: u8) -> Option<Self> {
        Some(match byte {
            1 => Self::Panic,
            2 => Self::HardFault,
            3 => Self::MemoryFault,
            4 => Self::BusFault,
            5 => Self::UsageFault,
            6 => Self::SecureFault,
            7 => Self::StackOverflow,
            8 => Self::Unexpected,
            9 => Self::Stall,
            10 => Self::Watchdog,
            11 => Self::Stuck,
            _ => return None,
        })
    }

    /// Names a fault by the exception number (IPSR) and the fault status.
    pub const fn of_fault(exception: u32, cfsr: u32) -> Self {
        if cfsr & CFSR_STKOF != 0 {
            return Self::StackOverflow;
        }
        match exception {
            3 => Self::HardFault,
            4 => Self::MemoryFault,
            5 => Self::BusFault,
            6 => Self::UsageFault,
            7 => Self::SecureFault,
            _ => Self::Unexpected,
        }
    }
}

/// Whether the exception frame at `frame` was written. `limit` is the stack
/// limit at the time of the fault.
///
/// A failed stacking leaves the stack pointer at the limit and no frame.
pub const fn frame_stacked(cfsr: u32, frame: u32, limit: u32) -> bool {
    cfsr & (CFSR_MSTKERR | CFSR_STKERR) == 0 && (cfsr & CFSR_STKOF == 0 || frame > limit)
}

/// The data address of a fault, or 0 if the processor gave none.
pub const fn fault_address(cfsr: u32, mmfar: u32, bfar: u32) -> u32 {
    if cfsr & CFSR_MMARVALID != 0 {
        mmfar
    } else if cfsr & CFSR_BFARVALID != 0 {
        bfar
    } else {
        0
    }
}

/// A short text of at most [`TEXT_BYTES`] bytes. Longer text is cut.
#[derive(Clone, Copy)]
pub struct Text {
    bytes: [u8; TEXT_BYTES],
    len: u8,
}

impl Text {
    pub const fn new() -> Self {
        Self {
            bytes: [0; TEXT_BYTES],
            len: 0,
        }
    }

    pub fn as_str(&self) -> &str {
        let bytes = self.bytes.get(..usize::from(self.len)).unwrap_or_default();
        core::str::from_utf8(bytes).unwrap_or_default()
    }

    /// Appends what fits, ending on a character boundary.
    pub fn push(&mut self, text: &str) {
        let used = usize::from(self.len);
        let mut take = text.len().min(TEXT_BYTES.saturating_sub(used));
        while !text.is_char_boundary(take) {
            take = take.saturating_sub(1);
        }
        let from = text.as_bytes().get(..take).unwrap_or_default();
        for (to, from) in self.bytes.iter_mut().skip(used).zip(from) {
            *to = *from;
        }
        // `take` is at most `TEXT_BYTES - used`, which fits a byte.
        self.len = self.len.saturating_add(take as u8);
    }

    /// Appends the end of a source path, which names the file best.
    pub fn push_path(&mut self, path: &str) {
        let mut start = path.len().saturating_sub(PATH_BYTES);
        while !path.is_char_boundary(start) {
            start = start.saturating_add(1);
        }
        self.push(path.get(start..).unwrap_or_default());
    }
}

impl Default for Text {
    fn default() -> Self {
        Self::new()
    }
}

impl fmt::Write for Text {
    /// Never fails: what does not fit is left out.
    fn write_str(&mut self, text: &str) -> fmt::Result {
        self.push(text);
        Ok(())
    }
}

impl PartialEq for Text {
    fn eq(&self, other: &Self) -> bool {
        self.as_str() == other.as_str()
    }
}

impl Eq for Text {}

impl fmt::Debug for Text {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        fmt::Debug::fmt(self.as_str(), f)
    }
}

/// What is known about one failure.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Record {
    /// Counts records since power on, see [`next_sequence`].
    pub sequence: u32,
    pub reason: Reason,
    /// The exception number, 0 for a panic.
    pub exception: u8,
    pub core: u8,
    /// Program counter and link register, 0 if not known.
    pub pc: u32,
    pub lr: u32,
    /// Fault status registers.
    pub cfsr: u32,
    pub hfsr: u32,
    /// The data address of the fault, 0 if not known.
    pub address: u32,
    /// Source line of a panic, else 0.
    pub line: u32,
    /// Milliseconds since start.
    pub uptime_ms: u64,
    /// Source file and message of a panic.
    pub text: Text,
}

impl Record {
    /// A record with every optional field empty.
    pub const fn new(reason: Reason, core: u8) -> Self {
        Self {
            sequence: 0,
            reason,
            exception: 0,
            core,
            pc: 0,
            lr: 0,
            cfsr: 0,
            hfsr: 0,
            address: 0,
            line: 0,
            uptime_ms: 0,
            text: Text::new(),
        }
    }

    pub fn encode(&self) -> [u8; RECORD_BYTES] {
        let mut out = [0; RECORD_BYTES];
        put(&mut out, AT_MAGIC, &MAGIC.to_le_bytes());
        put(&mut out, AT_SEQUENCE, &self.sequence.to_le_bytes());
        put(&mut out, AT_REASON, &[self.reason as u8]);
        put(&mut out, AT_EXCEPTION, &[self.exception]);
        put(&mut out, AT_CORE, &[self.core]);
        put(&mut out, AT_TEXT_LEN, &[self.text.len]);
        put(&mut out, AT_PC, &self.pc.to_le_bytes());
        put(&mut out, AT_LR, &self.lr.to_le_bytes());
        put(&mut out, AT_CFSR, &self.cfsr.to_le_bytes());
        put(&mut out, AT_HFSR, &self.hfsr.to_le_bytes());
        put(&mut out, AT_ADDRESS, &self.address.to_le_bytes());
        put(&mut out, AT_LINE, &self.line.to_le_bytes());
        put(&mut out, AT_UPTIME, &self.uptime_ms.to_le_bytes());
        put(&mut out, AT_TEXT, &self.text.bytes);
        let sum = checksum(out.get(..AT_CHECKSUM).unwrap_or_default());
        put(&mut out, AT_CHECKSUM, &sum.to_le_bytes());
        out
    }

    /// `None` unless the bytes are a whole record.
    pub fn decode(bytes: &[u8; RECORD_BYTES]) -> Option<Self> {
        let sum = checksum(bytes.get(..AT_CHECKSUM)?);
        if word(bytes, AT_MAGIC)? != MAGIC || word(bytes, AT_CHECKSUM)? != sum {
            return None;
        }
        let len = *bytes.get(AT_TEXT_LEN)?;
        let mut text = Text::new();
        let stored = bytes.get(AT_TEXT..AT_CHECKSUM)?;
        text.push(core::str::from_utf8(stored.get(..usize::from(len))?).ok()?);
        let uptime = bytes.get(AT_UPTIME..)?.first_chunk()?;
        Some(Self {
            sequence: word(bytes, AT_SEQUENCE)?,
            reason: Reason::from_byte(*bytes.get(AT_REASON)?)?,
            exception: *bytes.get(AT_EXCEPTION)?,
            core: *bytes.get(AT_CORE)?,
            pc: word(bytes, AT_PC)?,
            lr: word(bytes, AT_LR)?,
            cfsr: word(bytes, AT_CFSR)?,
            hfsr: word(bytes, AT_HFSR)?,
            address: word(bytes, AT_ADDRESS)?,
            line: word(bytes, AT_LINE)?,
            uptime_ms: u64::from_le_bytes(*uptime),
            text,
        })
    }
}

/// The sequence number of the next record, and what to store for the one after.
///
/// The stored pair is the number and its complement, so that memory after power
/// on starts again at 1.
pub const fn next_sequence(stored: [u32; 2]) -> (u32, [u32; 2]) {
    let [number, check] = stored;
    let next = if check == !number {
        number.wrapping_add(1)
    } else {
        1
    };
    (next, [next, !next])
}

/// CRC-32 (IEEE), bit by bit: it runs rarely and needs no table.
fn checksum(bytes: &[u8]) -> u32 {
    let mut crc = u32::MAX;
    for &byte in bytes {
        crc ^= u32::from(byte);
        for _ in 0..8 {
            let low = crc & 1;
            crc = (crc >> 1) ^ (0xedb8_8320 & low.wrapping_neg());
        }
    }
    !crc
}

fn put(out: &mut [u8], at: usize, value: &[u8]) {
    for (to, from) in out.iter_mut().skip(at).zip(value) {
        *to = *from;
    }
}

fn word(bytes: &[u8], at: usize) -> Option<u32> {
    bytes
        .get(at..)?
        .first_chunk()
        .map(|w| u32::from_le_bytes(*w))
}

#[cfg(test)]
mod tests;
