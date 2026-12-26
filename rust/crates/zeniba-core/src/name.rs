//! The names of services and topics.

/// Bytes in a service or topic name.
pub const NAME_MAX: usize = 16;

/// A valid name, filled up with zeros, which no name contains.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Name([u8; NAME_MAX]);

/// Whether a service or a topic can have this name: 1 to [`NAME_MAX`] bytes of
/// `a` to `z`, `0` to `9`, `_`, `-` and `.`, starting with a letter.
pub fn valid_name(name: &str) -> bool {
    Name::parse(name).is_some()
}

impl Name {
    pub(crate) fn parse(text: &str) -> Option<Self> {
        let allowed = |byte: u8| {
            byte.is_ascii_lowercase() || byte.is_ascii_digit() || matches!(byte, b'_' | b'-' | b'.')
        };
        let bytes = text.as_bytes();
        // Before the scan, which runs under the lock.
        if bytes.len() > NAME_MAX {
            return None;
        }
        if !bytes.first()?.is_ascii_lowercase() || !bytes.iter().all(|byte| allowed(*byte)) {
            return None;
        }
        let mut name = [0; NAME_MAX];
        name.get_mut(..bytes.len())?.copy_from_slice(bytes);
        Some(Self(name))
    }
}
