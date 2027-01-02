//! What is sent to the panel: an app's frame in one of two resolutions or a
//! strip of a system page, with rows of the system on top.
//!
//! The panel is mounted turned, so it takes the picture column by column, 240
//! rows high at most, each pixel RGB565 with the high byte first. A
//! [`Picture`] can only be built from arrays of the right width, and every one
//! lies inside the panel.

/// The picture as the wearer sees it.
pub const WIDTH: usize = 320;
pub const HEIGHT: usize = 240;
/// The low resolution, sent with every pixel doubled both ways.
pub const LOW_WIDTH: usize = WIDTH / 2;
pub const LOW_HEIGHT: usize = HEIGHT / 2;
/// Bytes of a whole column on the wire.
pub const COLUMN_BYTES: usize = HEIGHT * 2;

/// A row of RGB565 pixels at the panel's width, in native byte order.
pub type Row = [u16; WIDTH];
pub type LowRow = [u16; LOW_WIDTH];
/// A whole frame, row by row.
pub type High = [Row; HEIGHT];
pub type Low = [LowRow; LOW_HEIGHT];

#[derive(Clone, Copy)]
enum Base<'a> {
    High(&'a [Row]),
    /// `LOW_HEIGHT` rows.
    Low(&'a [LowRow]),
}

/// Whole rows of the panel, from [`Picture::top`] down.
#[derive(Clone, Copy)]
pub struct Picture<'a> {
    top: usize,
    /// 1 to `HEIGHT - top`.
    rows: usize,
    base: Base<'a>,
    /// Sent instead of the first rows of `base`.
    overlay: &'a [Row],
}

impl<'a> Picture<'a> {
    pub fn high(frame: &'a High) -> Self {
        Self::whole(Base::High(frame))
    }

    pub fn low(frame: &'a Low) -> Self {
        Self::whole(Base::Low(frame))
    }

    /// [`Picture::low`] of a part of a larger buffer.
    pub(crate) fn low_rows(rows: &'a [LowRow]) -> Self {
        Self::whole(Base::Low(rows))
    }

    fn whole(base: Base<'a>) -> Self {
        Self {
            top: 0,
            rows: HEIGHT,
            base,
            overlay: &[],
        }
    }

    /// Rows of the panel alone, from row `top` down. `None` if there are none
    /// or they reach below the panel.
    pub fn strip(top: usize, rows: &'a [Row]) -> Option<Self> {
        let end = top.checked_add(rows.len())?;
        (!rows.is_empty() && end <= HEIGHT).then_some(Self {
            top,
            rows: rows.len(),
            base: Base::High(rows),
            overlay: &[],
        })
    }

    /// Puts `rows`, in the panel's resolution, over the first rows of the
    /// picture. `None` if there are more of them than the picture has.
    pub fn with_overlay(self, rows: &'a [Row]) -> Option<Self> {
        (rows.len() <= self.rows).then_some(Self {
            overlay: rows,
            ..self
        })
    }

    /// The panel row of the first row.
    pub fn top(&self) -> usize {
        self.top
    }

    /// 1 to [`HEIGHT`].
    pub fn rows(&self) -> usize {
        self.rows
    }

    /// Whether it covers the whole panel.
    pub fn is_whole(&self) -> bool {
        self.rows == HEIGHT
    }

    /// Writes the panel columns from `first` on into `out`, one after another,
    /// as the wire takes them: each [`Picture::rows`] pixels, two bytes each.
    /// Only whole columns are written. Returns the part of `out` that was
    /// filled, which is empty from column [`WIDTH`] on.
    ///
    /// It reads row by row, because the frame may lie in PSRAM: there the
    /// pixels of one column are 640 bytes apart, so each is in another cache
    /// line, and the 240 lines of a column do not stay in the cache until the
    /// next column (they fall into 64 of its sets, which hold two lines each).
    /// With several columns at once, the neighbours in a row are read from the
    /// line that is already there.
    pub fn columns<'o>(&self, first: usize, out: &'o mut [u8]) -> &'o [u8] {
        let stride = self.rows * 2;
        let count = (out.len() / stride).min(WIDTH.saturating_sub(first));
        let Some(out) = out.get_mut(..count * stride) else {
            return &[];
        };
        for y in 0..self.rows {
            // The row that shows at `y`, and how far a column is shifted to
            // find its pixel in it.
            let (row, shift): (Option<&[u16]>, u32) = match (self.overlay.get(y), self.base) {
                (Some(row), _) => (Some(row), 0),
                (None, Base::High(rows)) => (rows.get(y).map(|row| row.as_slice()), 0),
                (None, Base::Low(rows)) => (rows.get(y / 2).map(|row| row.as_slice()), 1),
            };
            let Some(row) = row else { continue };
            for (i, column) in out.chunks_exact_mut(stride).enumerate() {
                if let Some(to) = column.as_chunks_mut::<2>().0.get_mut(y)
                    && let Some(pixel) = row.get((first + i) >> shift)
                {
                    *to = pixel.to_be_bytes();
                }
            }
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A pixel that names its place: the row in the high byte and the low
    /// eight bits of the column.
    fn place(x: usize, y: usize) -> u16 {
        ((y << 8) | (x & 0xff)) as u16
    }

    fn high() -> High {
        core::array::from_fn(|y| core::array::from_fn(|x| place(x, y)))
    }

    fn low() -> Low {
        core::array::from_fn(|y| core::array::from_fn(|x| place(x, y)))
    }

    #[test]
    fn high_columns_at_the_edges() {
        let frame = high();
        let picture = Picture::high(&frame);
        let mut out = [0; COLUMN_BYTES];
        // Row first, column second, so the high byte comes first.
        let column = picture.columns(0, &mut out);
        assert_eq!(column.len(), 480);
        assert_eq!(column.first_chunk(), Some(&[0, 0, 1, 0]));
        assert_eq!(column.last_chunk(), Some(&[238, 0, 239, 0]));
        // Column 319 is 0x13f, of which the pixel keeps 0x3f.
        let column = picture.columns(319, &mut out);
        assert_eq!(column.first_chunk(), Some(&[0, 63, 1, 63]));
        assert_eq!(column.last_chunk(), Some(&[238, 63, 239, 63]));
    }

    #[test]
    fn low_doubles_both_ways() {
        let frame = low();
        let picture = Picture::low(&frame);
        let mut out = [0; 2 * COLUMN_BYTES];
        let columns = picture.columns(0, &mut out);
        let (first, second) = columns.split_at(COLUMN_BYTES);
        assert_eq!(first, second);
        assert_eq!(first.first_chunk(), Some(&[0, 0, 0, 0, 1, 0, 1, 0]));
        let columns = picture.columns(318, &mut out);
        let (first, second) = columns.split_at(COLUMN_BYTES);
        assert_eq!(first, second);
        // Source column 159 and source row 119.
        assert_eq!(first.last_chunk(), Some(&[119, 159, 119, 159]));
    }

    #[test]
    fn several_columns_follow_one_another_and_end_with_the_panel() {
        let frame = high();
        let picture = Picture::high(&frame);
        let mut out = [0; 8 * COLUMN_BYTES + 100];
        // Only whole columns.
        assert_eq!(picture.columns(0, &mut out).len(), 3840);
        let columns = picture.columns(316, &mut out);
        assert_eq!(columns.len(), 4 * COLUMN_BYTES);
        // Columns 316 and 317, rows 0.
        assert_eq!(columns.get(..2), Some(&[0, 60][..]));
        assert_eq!(columns.get(480..482), Some(&[0, 61][..]));
        assert!(picture.columns(320, &mut out).is_empty());
        assert!(picture.columns(usize::MAX, &mut out).is_empty());
        assert!(picture.columns(0, &mut [0; 479]).is_empty());
    }

    #[test]
    fn overlay_ends_at_a_row_border() {
        let frame = low();
        let overlay: [Row; 3] = [[0xabcd; WIDTH]; 3];
        let picture = Picture::low(&frame).with_overlay(&overlay).unwrap();
        let mut out = [0; COLUMN_BYTES];
        let column = picture.columns(0, &mut out);
        // Three rows of the overlay, then the second half of source row 1.
        assert_eq!(
            column.first_chunk(),
            Some(&[0xab, 0xcd, 0xab, 0xcd, 0xab, 0xcd, 1, 0, 2, 0])
        );
        assert!(picture.is_whole());
    }

    #[test]
    fn a_strip_is_sent_alone() {
        let rows: [Row; 40] = core::array::from_fn(|y| core::array::from_fn(|x| place(x, y)));
        let picture = Picture::strip(200, &rows).unwrap();
        assert_eq!((picture.top(), picture.rows()), (200, 40));
        assert!(!picture.is_whole());
        let mut out = [0; 3840];
        // 80 bytes a column.
        let columns = picture.columns(10, &mut out);
        assert_eq!(columns.len(), 48 * 80);
        assert_eq!(columns.get(78..82), Some(&[39, 10, 0, 11][..]));
    }

    #[test]
    fn nothing_outside_the_panel() {
        let rows: [Row; 41] = [[0; WIDTH]; 41];
        assert!(Picture::strip(200, &rows).is_none());
        assert!(Picture::strip(199, &rows).is_some());
        assert!(Picture::strip(0, &[]).is_none());
        assert!(Picture::strip(usize::MAX, &rows).is_none());
        let strip = Picture::strip(0, &rows[..40]).unwrap();
        assert!(strip.with_overlay(&rows).is_none());
        assert!(strip.with_overlay(&rows[..40]).is_some());
    }
}
