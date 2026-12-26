//! An app's frame and the strip of the system.

use zeniba_draw::picture::{HEIGHT, High, Low, Picture, Row};

/// Rows of a notice, and of each part of a page.
pub const STRIP: usize = 40;
/// Strips of a page.
pub const STRIPS: u8 = (HEIGHT / STRIP) as u8;
const _: () = assert!(STRIPS as usize * STRIP == HEIGHT);

/// Rows of the panel that the system draws into.
pub type Strip = [Row; STRIP];

/// The frame of the foreground process. Who holds the value may use the
/// memory: the app while it draws, the compositor while the app waits in
/// `present` or is paused.
pub enum Frame<'m> {
    High(&'m mut High),
    Low(&'m mut Low),
}

impl Frame<'_> {
    pub(crate) fn picture(&self) -> Picture<'_> {
        match self {
            Self::High(rows) => Picture::high(rows),
            Self::Low(rows) => Picture::low(rows),
        }
    }

    /// The first rows as the panel shows them, doubled for the low resolution.
    pub(crate) fn copy_top(&self, out: &mut Strip) {
        match self {
            Self::High(rows) => {
                for (to, from) in out.iter_mut().zip(rows.iter()) {
                    *to = *from;
                }
            }
            Self::Low(rows) => {
                for (y, to) in out.iter_mut().enumerate() {
                    let Some(from) = rows.get(y / 2) else {
                        continue;
                    };
                    for (pair, &pixel) in to.as_chunks_mut::<2>().0.iter_mut().zip(from) {
                        *pair = [pixel; 2];
                    }
                }
            }
        }
    }
}
