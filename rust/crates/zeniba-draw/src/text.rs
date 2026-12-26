//! Sizes of text and lines of a width. Drawing uses the same numbers, so what
//! is measured is what is drawn. A text is drawn at whole multiples of the
//! font, with one blank column between characters. Every character takes one
//! cell, also one that the font does not have.

use crate::font::{GLYPH_H, GLYPH_W};

/// From the left edge of a character to that of the next.
pub const fn advance(scale: u32) -> u64 {
    (GLYPH_W as u64 + 1) * scale as u64
}

/// The height of a line.
pub fn height(scale: u32) -> u32 {
    GLYPH_H.saturating_mul(scale)
}

/// The width of `text` without a blank column at the end.
pub fn width(text: &str, scale: u32) -> u32 {
    let n = text.chars().count() as u64;
    let columns = n.saturating_mul(advance(scale));
    u32::try_from(columns.saturating_sub(u64::from(scale))).unwrap_or(u32::MAX)
}

/// How many characters fit into `width`.
pub fn fits(width: u32, scale: u32) -> usize {
    if scale == 0 {
        return 0;
    }
    ((u64::from(width) + u64::from(scale)) / advance(scale)) as usize
}

/// The lines of `text`, each at most `width` wide. A line ends at `\n`, else at
/// the last space that fits; a longer word is cut anywhere. The spaces at a
/// break are not part of a line. There are none if not one character fits.
pub fn lines(text: &str, width: u32, scale: u32) -> Lines<'_> {
    Lines {
        rest: text,
        max: fits(width, scale),
    }
}

/// From [`lines`].
#[derive(Clone)]
pub struct Lines<'a> {
    rest: &'a str,
    max: usize,
}

impl<'a> Iterator for Lines<'a> {
    type Item = &'a str;

    fn next(&mut self) -> Option<&'a str> {
        if self.max == 0 || self.rest.is_empty() {
            return None;
        }
        let text = self.rest;
        // The last space that may end the line, and where the line is full.
        let mut space = None;
        let mut full = None;
        for (count, (at, c)) in text.char_indices().enumerate() {
            if c == '\n' {
                self.rest = text.get(at + 1..).unwrap_or_default();
                return text.get(..at);
            }
            // A space just past the last cell can still end the line.
            if c == ' ' && count <= self.max {
                space = Some(at);
            }
            if count == self.max {
                full = Some(at);
                break;
            }
        }
        let Some(full) = full else {
            self.rest = "";
            return Some(text);
        };
        let line = space
            .and_then(|at| text.get(..at))
            .map(|line| line.trim_end_matches(' '))
            .filter(|line| !line.is_empty());
        match line {
            Some(line) => {
                let after = text.get(line.len()..).unwrap_or_default();
                let after = after.trim_start_matches(' ');
                // The break at the width stands for a `\n` right after it.
                self.rest = after.strip_prefix('\n').unwrap_or(after);
                Some(line)
            }
            None => {
                let (line, rest) = text.split_at_checked(full)?;
                self.rest = rest.strip_prefix('\n').unwrap_or(rest);
                Some(line)
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn broken(text: &str, cells: u32) -> [&str; 6] {
        let mut out = ["-"; 6];
        for (to, line) in out.iter_mut().zip(lines(text, cells * 6 - 1, 1)) {
            *to = line;
        }
        out
    }

    #[test]
    fn widths() {
        assert_eq!(width("", 3), 0);
        assert_eq!(width("A", 1), 5);
        assert_eq!(width("AB", 2), 22);
        // Characters and not bytes.
        assert_eq!(width("é€", 1), 11);
        assert_eq!(width("AB", u32::MAX), u32::MAX);
        assert_eq!(fits(11, 1), 2);
        assert_eq!(fits(10, 1), 1);
        assert_eq!(fits(4, 1), 0);
        assert_eq!(fits(u32::MAX, 0), 0);
        assert_eq!(fits(u32::MAX, u32::MAX), 0);
    }

    #[test]
    fn breaks_at_spaces_and_cuts_long_words() {
        assert_eq!(
            broken("one two three", 7),
            ["one two", "three", "-", "-", "-", "-"]
        );
        assert_eq!(
            broken("abcdefghij kl", 4),
            ["abcd", "efgh", "ij", "kl", "-", "-"]
        );
        assert_eq!(
            broken("  abcdefg", 5),
            ["  abc", "defg", "-", "-", "-", "-"]
        );
        assert_eq!(broken("ab    cd", 3), ["ab", "cd", "-", "-", "-", "-"]);
        assert_eq!(broken("ééé éé", 3), ["ééé", "éé", "-", "-", "-", "-"]);
    }

    #[test]
    fn newlines() {
        assert_eq!(broken("a\n\nb\n", 3), ["a", "", "b", "-", "-", "-"]);
        assert_eq!(broken("abc\nd", 3), ["abc", "d", "-", "-", "-", "-"]);
        assert_eq!(broken("abc   \nd", 3), ["abc", "d", "-", "-", "-", "-"]);
        assert_eq!(broken("", 3), ["-"; 6]);
        assert_eq!(lines("abc", 4, 1).count(), 0);
        assert_eq!(lines("abc", 100, 0).count(), 0);
    }
}
