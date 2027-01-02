//! Drawing into borrowed rows: a whole frame of either resolution, or one strip
//! after the other of a page, with the same drawing code and the same numbers.
//!
//! Every coordinate and size is safe: what is outside the rows is left out.

use core::ops::Range;

use crate::font::{self, GLYPH_H, GLYPH_W};
use crate::text;

/// Rows of `W` RGB565 pixels, placed in a picture.
pub struct Canvas<'a, const W: usize> {
    rows: &'a mut [[u16; W]],
    /// The picture's coordinates of the first pixel of the first row.
    left: i64,
    top: i64,
}

/// The part of `0..size` that `len` from `start` covers, `origin` being the
/// picture coordinate of 0.
fn span(start: i64, len: i64, origin: i64, size: usize) -> Range<usize> {
    let size = size as i64;
    let at = start.saturating_sub(origin);
    let from = at.clamp(0, size);
    let to = at.saturating_add(len).clamp(from, size);
    from as usize..to as usize
}

impl<'a, const W: usize> Canvas<'a, W> {
    /// Rows that start at the top left of the picture.
    pub fn new(rows: &'a mut [[u16; W]]) -> Self {
        Self::at(rows, 0, 0)
    }

    /// Rows whose first pixel is at `left`, `top` of the picture. A strip of a
    /// page starts at 0 and its first panel row.
    pub fn at(rows: &'a mut [[u16; W]], left: i32, top: i32) -> Self {
        Self {
            rows,
            left: left.into(),
            top: top.into(),
        }
    }

    /// Every pixel of the rows.
    pub fn clear(&mut self, colour: u16) -> usize {
        self.rows.as_flattened_mut().fill(colour);
        self.rows.as_flattened().len()
    }

    /// The number of pixels written.
    pub fn fill_rect(&mut self, x: i32, y: i32, width: u32, height: u32, colour: u16) -> usize {
        self.fill(x.into(), y.into(), width.into(), height.into(), colour)
    }

    fn fill(&mut self, x: i64, y: i64, width: i64, height: i64, colour: u16) -> usize {
        let columns = span(x, width, self.left, W);
        let rows = span(y, height, self.top, self.rows.len());
        let written = columns.len() * rows.len();
        for row in self.rows.get_mut(rows).unwrap_or_default() {
            if let Some(part) = row.get_mut(columns.clone()) {
                part.fill(colour);
            }
        }
        written
    }

    /// Draws `text` with its top left corner at `x`, `y`, each pixel of the
    /// font `scale` pixels wide and high. Only the pixels of the characters are
    /// written. A scale of 0 draws nothing. There are no lines: see
    /// [`text::lines`].
    /// It looks at every character up to the right edge, also those left of
    /// the picture: a caller with a text of any length limits it. The number of
    /// pixels written is returned, which is the pixels of the picture at most.
    pub fn text(&mut self, x: i32, y: i32, text: &str, scale: u32, colour: u16) -> usize {
        let size = i64::from(scale);
        let y = i64::from(y);
        let bottom = self.top.saturating_add(self.rows.len() as i64);
        if scale == 0 || y >= bottom || y + i64::from(GLYPH_H) * size <= self.top {
            return 0;
        }
        let mut written = 0;
        let right = self.left.saturating_add(W as i64);
        // Stays below `right` plus one character, so it cannot overflow.
        let mut at = i64::from(x);
        for c in text.chars() {
            if at >= right {
                break;
            }
            if at + i64::from(GLYPH_W) * size > self.left {
                for (row, &bits) in (0..).zip(font::glyph(c)) {
                    for column in 0..i64::from(GLYPH_W) {
                        if bits & (0x10 >> column) != 0 {
                            written +=
                                self.fill(at + column * size, y + row * size, size, size, colour);
                        }
                    }
                }
            }
            at += text::advance(scale) as i64;
        }
        written
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const INK: u16 = 0xffff;

    /// The pixels of `c` alone, row by row.
    fn cell(c: char) -> [bool; 35] {
        let mut rows = [[0; 5]; 7];
        let mut utf8 = [0; 4];
        Canvas::new(&mut rows).text(0, 0, c.encode_utf8(&mut utf8), 1, INK);
        let mut out = [false; 35];
        for (to, &pixel) in out.iter_mut().zip(rows.as_flattened()) {
            *to = pixel == INK;
        }
        out
    }

    fn ink(cell: &[bool]) -> usize {
        cell.iter().filter(|&&set| set).count()
    }

    fn printable() -> impl Iterator<Item = char> + Clone {
        ' '..='~'
    }

    #[test]
    fn font_covers_printable_ascii() {
        assert_eq!(ink(&cell(' ')), 0);
        for c in printable().skip(1) {
            let n = ink(&cell(c));
            assert!(n > 0 && n < 35, "{c}");
        }
        for (i, a) in printable().enumerate() {
            for b in printable().skip(i + 1) {
                assert_ne!(cell(a), cell(b), "{a} {b}");
            }
        }
        for c in 'a'..='z' {
            let lower = cell(c);
            let upper = cell(c.to_ascii_uppercase());
            let differ = lower.iter().zip(&upper).filter(|(a, b)| a != b).count();
            assert!(differ >= 4, "{c}");
            assert!(ink(&upper[..5]) > 0, "{c}");
            if !"bdfhijklt".contains(c) {
                assert_eq!(ink(&lower[..5]), 0, "{c}");
            }
        }
        // The block, for one character of several bytes too.
        for c in ['\u{7f}', '\u{80}', '\n', 'é', '€', '\u{10ffff}'] {
            assert_eq!(ink(&cell(c)), 35, "{c:?}");
        }
    }

    #[test]
    fn a_character_of_several_bytes_takes_one_cell() {
        let mut rows = [[0; 17]; 7];
        Canvas::new(&mut rows).text(0, 0, "€.", 1, INK);
        assert_eq!(rows[0][..7], [INK, INK, INK, INK, INK, 0, 0]);
        assert_eq!(rows[6][6..11], [0, INK, INK, 0, 0]);
        assert_eq!(text::width("€.", 1), 11);
    }

    #[test]
    fn scale_multiplies_both_ways() {
        let mut rows = [[0; 12]; 16];
        // `'`: column 2 in the first two rows of the glyph.
        Canvas::new(&mut rows).text(1, 1, "'", 2, INK);
        for (y, row) in rows.iter().enumerate() {
            for (x, &pixel) in row.iter().enumerate() {
                let set = (5..7).contains(&x) && (1..5).contains(&y);
                assert_eq!(pixel == INK, set, "{x} {y}");
            }
        }
    }

    #[test]
    fn rectangles_are_clipped_at_each_edge() {
        type Rows = [[u16; 4]; 3];
        let drawn = |x, y, w, h| {
            let mut rows: Rows = [[0; 4]; 3];
            Canvas::new(&mut rows).fill_rect(x, y, w, h, 1);
            rows.map(|row| {
                row.iter()
                    .rev()
                    .fold(0, |bits, &p| bits << 1 | u8::from(p != 0))
            })
        };
        // Bit 0 is the left column.
        assert_eq!(drawn(-1, 0, 2, 1), [1, 0, 0]);
        assert_eq!(drawn(3, 1, 9, 1), [0, 8, 0]);
        assert_eq!(drawn(1, -5, 1, 6), [2, 0, 0]);
        assert_eq!(drawn(1, 2, 1, 6), [0, 0, 2]);
        assert_eq!(drawn(4, 0, 1, 1), [0; 3]);
        assert_eq!(drawn(0, 0, 0, 1), [0; 3]);
        assert_eq!(drawn(i32::MIN, i32::MIN, u32::MAX, u32::MAX), [15; 3]);
        assert_eq!(drawn(i32::MIN, 0, 1, 1), [0; 3]);
        assert_eq!(drawn(i32::MAX, i32::MAX, u32::MAX, u32::MAX), [0; 3]);
    }

    #[test]
    fn text_is_clipped_at_each_edge() {
        // A block: 5x7 pixels, moved over a canvas of 4x3.
        let drawn = |x, y, scale| {
            let mut rows = [[0; 4]; 3];
            Canvas::new(&mut rows).text(x, y, "€€€", scale, 1);
            rows.as_flattened()
                .iter()
                .filter(|&&pixel| pixel == 1)
                .count()
        };
        assert_eq!(drawn(0, 0, 1), 12);
        assert_eq!(drawn(-4, 0, 1), 3 + 6);
        assert_eq!(drawn(3, -6, 1), 1);
        assert_eq!(drawn(3, 2, 1), 1);
        assert_eq!(drawn(4, 0, 1), 0);
        assert_eq!(drawn(0, 3, 1), 0);
        assert_eq!(drawn(0, -7, 1), 0);
        assert_eq!(drawn(-17, 0, 1), 0);
        assert_eq!(drawn(0, 0, 0), 0);
        assert_eq!(drawn(0, 0, u32::MAX), 12);
        assert_eq!(drawn(i32::MIN, i32::MIN, u32::MAX), 12);
        assert_eq!(drawn(i32::MAX, i32::MAX, u32::MAX), 0);
        assert_eq!(drawn(i32::MIN, 0, 1), 0);
    }

    /// A page with things over the borders of its strips.
    fn page(canvas: &mut Canvas<'_, 64>) {
        canvas.clear(3);
        canvas.fill_rect(-2, 6, 30, 12, 5);
        canvas.text(1, 5, "Strip", 1, 7);
        canvas.text(-3, 13, "of a page", 2, 9);
        canvas.fill_rect(60, -1, 9, 99, 11);
    }

    #[test]
    fn a_page_in_strips_equals_the_page_whole() {
        let mut whole = [[0; 64]; 32];
        page(&mut Canvas::new(&mut whole));
        for (n, part) in (0..).zip(whole.as_chunks::<8>().0) {
            let mut strip = [[0xaaaa; 64]; 8];
            page(&mut Canvas::at(&mut strip, 0, n * 8));
            assert_eq!(strip, *part, "strip {n}");
            assert!(strip.as_flattened().contains(&11));
        }
    }
}
