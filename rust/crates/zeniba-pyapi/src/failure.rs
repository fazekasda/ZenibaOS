//! What ended a program, as the facts that an error page shows.
//!
//! The VM says which field of its report it writes, see
//! [`zeniba_py::ReportPart`]. So each is taken from its own bytes, and nothing
//! that a program puts into a message, the name of a class or a path changes
//! another. The text of the report is never searched.

use zeniba_py::ReportPart;

/// The start of one field. It keeps more than an error page shows, so that the
/// page says that it has cut.
#[derive(Clone, Copy)]
pub struct Start<const N: usize> {
    bytes: [u8; N],
    len: usize,
}

impl<const N: usize> Start<N> {
    const EMPTY: Self = Self {
        bytes: [0; N],
        len: 0,
    };

    fn push(&mut self, bytes: &[u8]) {
        let room = self.bytes.get_mut(self.len..).unwrap_or_default();
        let taken = room.len().min(bytes.len());
        if let (Some(to), Some(from)) = (room.get_mut(..taken), bytes.get(..taken)) {
            to.copy_from_slice(from);
        }
        self.len += taken;
    }

    /// Up to the last whole character.
    #[must_use]
    pub fn as_str(&self) -> &str {
        let bytes = self.bytes.get(..self.len).unwrap_or_default();
        match core::str::from_utf8(bytes) {
            Ok(text) => text,
            Err(error) => {
                let whole = bytes.get(..error.valid_up_to()).unwrap_or_default();
                core::str::from_utf8(whole).unwrap_or_default()
            }
        }
    }
}

/// The facts of one failure. Empty without one.
#[derive(Clone, Copy)]
pub struct Failure {
    pub class: Start<52>,
    pub message: Start<260>,
    /// Of the innermost frame, as `line`. For a `SyntaxError` the source that
    /// has it.
    pub file: Start<68>,
    /// 0 without a line.
    pub line: u32,
    part: ReportPart,
    /// A class has been said, whatever its name.
    said: bool,
}

impl Failure {
    pub(crate) const EMPTY: Self = Self {
        class: Start::EMPTY,
        message: Start::EMPTY,
        file: Start::EMPTY,
        line: 0,
        part: ReportPart::Other,
        said: false,
    };

    pub(crate) fn begin(&mut self, part: ReportPart) {
        // The frames come from the outermost on: each replaces the one before.
        if part == ReportPart::Frame {
            self.file = Start::EMPTY;
            self.line = 0;
        }
        self.said |= part == ReportPart::Class;
        self.part = part;
    }

    pub(crate) fn said(&self) -> bool {
        self.said
    }

    pub(crate) fn push(&mut self, bytes: &[u8]) {
        match self.part {
            ReportPart::Class => self.class.push(bytes),
            ReportPart::Message => self.message.push(bytes),
            ReportPart::File => self.file.push(bytes),
            ReportPart::Line => {
                for digit in bytes.iter().filter(|byte| byte.is_ascii_digit()) {
                    let value = u32::from(digit - b'0');
                    self.line = self.line.saturating_mul(10).saturating_add(value);
                }
            }
            ReportPart::Frame | ReportPart::Other => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_start_keeps_the_good_part_of_bytes_that_are_not_utf8() {
        let mut start = Start::<16>::EMPTY;
        start.push(b"good ");
        start.push(b"\xff and more");
        assert_eq!(start.as_str(), "good ");
        let mut start = Start::<4>::EMPTY;
        start.push("ab\u{20ac}".as_bytes());
        assert_eq!(start.as_str(), "ab");
    }
}
