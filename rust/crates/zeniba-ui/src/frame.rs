//! An app's frame and the strip of the system.

use zeniba_draw::picture::{HEIGHT, Row};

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
pub use zeniba_draw::frame::Frame;

/// The first rows of the panel, as `frame` shows them.
pub(crate) fn copy_top(frame: &Frame<'_>, out: &mut Strip) {
    for (y, to) in out.iter_mut().enumerate() {
        frame.copy_row(y, to);
    }
}
