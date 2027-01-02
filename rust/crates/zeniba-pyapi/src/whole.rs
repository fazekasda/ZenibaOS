//! Output in pieces of whole characters, for a log that takes only text.

/// Keeps the bytes of a character that one piece of output has cut, until the
/// next has the rest.
#[derive(Default)]
pub struct Whole {
    kept: [u8; 4],
    len: usize,
}

impl Whole {
    pub const fn new() -> Self {
        Self {
            kept: [0; 4],
            len: 0,
        }
    }

    /// Gives `out` the text of `bytes`, in order and in pieces. What is no
    /// UTF-8 comes as `?`.
    pub fn take(&mut self, mut bytes: &[u8], mut out: impl FnMut(&str)) {
        // Byte by byte until the cut character is whole or is seen to be none.
        while self.len > 0 {
            let Some((&next, rest)) = bytes.split_first() else {
                return;
            };
            if let Some(place) = self.kept.get_mut(self.len) {
                *place = next;
            }
            let joined = self.kept.get(..=self.len).unwrap_or_default();
            match core::str::from_utf8(joined) {
                Ok(text) => {
                    out(text);
                    self.len = 0;
                    bytes = rest;
                }
                // Still only a start.
                Err(error) if error.error_len().is_none() => {
                    self.len += 1;
                    bytes = rest;
                }
                // `next` does not go on with it, and is looked at again.
                Err(_) => {
                    out("?");
                    self.len = 0;
                }
            }
        }
        let mut chunks = bytes.utf8_chunks().peekable();
        while let Some(chunk) = chunks.next() {
            if !chunk.valid().is_empty() {
                out(chunk.valid());
            }
            let bad = chunk.invalid();
            if bad.is_empty() {
                continue;
            }
            let cut = chunks.peek().is_none()
                && core::str::from_utf8(bad).is_err_and(|error| error.error_len().is_none());
            if cut {
                if let Some(kept) = self.kept.get_mut(..bad.len()) {
                    kept.copy_from_slice(bad);
                    self.len = bad.len();
                }
            } else {
                out("?");
            }
        }
    }
}

#[cfg(test)]
mod tests {
    extern crate std;

    use std::string::String;

    use super::*;

    #[test]
    fn a_character_that_is_cut_between_pieces_comes_whole() {
        let text = "a\u{e9}b\u{20ac}c\u{1f600}d";
        for size in 1..=text.len() {
            let mut whole = Whole::new();
            let mut got = String::new();
            for piece in text.as_bytes().chunks(size) {
                whole.take(piece, |part| got.push_str(part));
            }
            assert_eq!(got, text, "pieces of {size}");
        }
        let mut whole = Whole::new();
        let mut got = String::new();
        for piece in [&b"x\xffy\xe2"[..], b"z"] {
            whole.take(piece, |part| got.push_str(part));
        }
        assert_eq!(got, "x?y?z");
    }
}
