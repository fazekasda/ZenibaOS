//! Character positions and the search for a needle, each in pieces.
//!
//! Both follow `py/objstrunicode.c` and `find_subbytes` of `py/objstr.c`.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstrunicode.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2016 Paul Sokolovsky
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstr.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky

/// Whether a byte goes on with a character of UTF-8.
pub(crate) fn is_continuation(byte: u8) -> bool {
    byte & 0xc0 == 0x80
}

/// The bytes of the character that starts at `at`.
pub(crate) fn char_len(text: &[u8], at: usize) -> usize {
    let rest = text.get(at.saturating_add(1)..).unwrap_or_default();
    1 + rest.iter().take_while(|&&b| is_continuation(b)).count()
}

/// The code point of a text of one character. 0 for an empty text.
pub(crate) fn code_point(text: &[u8]) -> u32 {
    let valid = core::str::from_utf8(text).ok();
    valid.and_then(|s| s.chars().next()).map_or(0, u32::from)
}

/// The place of a character that an index asks for.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Place {
    /// The character starts at this byte.
    At(usize),
    /// The index is beyond the text. A slice is cut to this byte.
    Beyond(usize),
    More,
}

/// Walks to a character as `str_index_to_ptr` does. `left` characters are
/// still to be passed, from the front or from the end. `pos` starts at 0, or at
/// the length for the end.
pub(crate) fn walk(
    text: &[u8],
    pos: &mut usize,
    left: &mut usize,
    back: bool,
    budget: &mut usize,
) -> Place {
    loop {
        if back {
            if *left == 0 {
                return Place::At(*pos);
            }
            if *pos == 0 {
                return Place::Beyond(0);
            }
        } else {
            if *pos >= text.len() {
                return Place::Beyond(text.len());
            }
            if *left == 0 {
                return Place::At(*pos);
            }
        }
        if *budget == 0 {
            return Place::More;
        }
        let step = match back {
            false => {
                let step = char_len(text, *pos);
                *pos += step;
                step
            }
            true => {
                let before = *pos;
                *pos -= 1;
                while *pos > 0 && text.get(*pos).is_some_and(|&b| is_continuation(b)) {
                    *pos -= 1;
                }
                before - *pos
            }
        };
        *left -= 1;
        *budget = budget.saturating_sub(step);
    }
}

/// How far a search for a needle has come. It looks at the starts from `at`
/// on, upwards or downwards, and `matched` bytes of the needle are known to
/// be there.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(crate) struct Search {
    pub(crate) at: usize,
    pub(crate) matched: usize,
}

/// What a step of a [`Search`] found.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Found {
    At(usize),
    Nowhere,
    More,
}

impl Search {
    /// The start of a search for a needle of `len` bytes between `low` and
    /// `high`. `None` if it does not fit there.
    #[cfg(test)]
    pub(crate) fn new(low: usize, high: usize, len: usize, back: bool) -> Option<Self> {
        let last = high.checked_sub(len).filter(|&last| last >= low)?;
        Some(Self {
            at: if back { last } else { low },
            matched: 0,
        })
    }

    /// Looks for the needle in `text`, between the same bounds as
    /// [`Self::new`] got. Each byte that is compared costs 1.
    pub(crate) fn step(
        &mut self,
        text: &[u8],
        needle: &[u8],
        (low, high): (usize, usize),
        back: bool,
        budget: &mut usize,
    ) -> Found {
        loop {
            let Some(&wanted) = needle.get(self.matched) else {
                return Found::At(self.at);
            };
            if *budget == 0 {
                return Found::More;
            }
            *budget -= 1;
            if text.get(self.at + self.matched) == Some(&wanted) {
                self.matched += 1;
                continue;
            }
            self.matched = 0;
            match back {
                false if self.at + needle.len() < high => self.at += 1,
                true if self.at > low => self.at -= 1,
                _ => return Found::Nowhere,
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Runs a walk with `budget` at a time.
    fn place(text: &str, index: i32, budget: usize) -> Place {
        let back = index < 0;
        let mut pos = if back { text.len() } else { 0 };
        let mut left = index.unsigned_abs() as usize;
        loop {
            let mut budget = budget;
            match walk(text.as_bytes(), &mut pos, &mut left, back, &mut budget) {
                Place::More => {}
                place => return place,
            }
        }
    }

    #[test]
    fn a_character_is_found_from_both_ends() {
        // "a", 2 bytes, 3 bytes, 4 bytes: they start at 0, 1, 3 and 6.
        let text = "a\u{e9}\u{20ac}\u{1f600}";
        for budget in [1, 100] {
            for (index, expected) in [
                (0, Place::At(0)),
                (2, Place::At(3)),
                (3, Place::At(6)),
                (4, Place::Beyond(10)),
                (-1, Place::At(6)),
                (-4, Place::At(0)),
                (-5, Place::Beyond(0)),
            ] {
                assert_eq!(place(text, index, budget), expected, "{index}");
            }
        }
        assert_eq!(place("", 0, 1), Place::Beyond(0));
        assert_eq!(place("", -1, 1), Place::Beyond(0));
        assert_eq!(code_point("\u{20ac}".as_bytes()), 0x20ac);
    }

    fn find(text: &[u8], needle: &[u8], back: bool, budget: usize) -> Option<usize> {
        let mut search = Search::new(0, text.len(), needle.len(), back)?;
        loop {
            let mut budget = budget;
            let bounds = (0, text.len());
            match search.step(text, needle, bounds, back, &mut budget) {
                Found::At(at) => return Some(at),
                Found::Nowhere => return None,
                Found::More => {}
            }
        }
    }

    #[test]
    fn a_needle_is_found_in_pieces_from_both_ends() {
        for budget in [1, 3, 100] {
            assert_eq!(find(b"aaabaaab", b"aab", false, budget), Some(1));
            assert_eq!(find(b"aaabaaab", b"aab", true, budget), Some(5));
            assert_eq!(find(b"aaaa", b"b", false, budget), None);
            assert_eq!(find(b"ab", b"abc", false, budget), None);
            assert_eq!(find(b"ab", b"", false, budget), Some(0));
            assert_eq!(find(b"ab", b"", true, budget), Some(2));
        }
    }
}
