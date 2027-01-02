//! The memory of an app's picture.
//!
//! It is one buffer of the panel's size. A program that draws in the low
//! resolution uses its first quarter, so that a change of resolution needs no
//! other memory.

use crate::canvas::Canvas;
use crate::picture::{HEIGHT, High, LOW_HEIGHT, LOW_WIDTH, LowRow, Picture, Row, WIDTH};

/// A frame and the resolution that it holds.
pub struct Frame<'m> {
    memory: &'m mut High,
    low: bool,
}

impl<'m> Frame<'m> {
    /// A frame of the high resolution.
    pub fn new(memory: &'m mut High) -> Self {
        Self { memory, low: false }
    }

    #[must_use]
    pub fn is_low(&self) -> bool {
        self.low
    }

    /// Changes the resolution and clears to black, if it is another one.
    pub fn set_low(&mut self, low: bool) {
        if self.low != low {
            self.low = low;
            self.memory.as_flattened_mut().fill(0);
        }
    }

    #[must_use]
    pub fn width(&self) -> usize {
        if self.low { LOW_WIDTH } else { WIDTH }
    }

    #[must_use]
    pub fn height(&self) -> usize {
        if self.low { LOW_HEIGHT } else { HEIGHT }
    }

    /// The memory, as it was lent.
    #[must_use]
    pub fn into_memory(self) -> &'m mut High {
        self.memory
    }

    /// Black and of the high resolution, for a process that gets the memory of
    /// another.
    pub fn reset(&mut self) {
        self.low = false;
        self.memory.as_flattened_mut().fill(0);
    }

    fn low_rows(memory: &High) -> &[LowRow] {
        let pixels = memory.as_flattened();
        let pixels = pixels.get(..LOW_WIDTH * LOW_HEIGHT).unwrap_or_default();
        pixels.as_chunks().0
    }

    fn low_rows_mut(&mut self) -> &mut [LowRow] {
        let pixels = self.memory.as_flattened_mut();
        let pixels = pixels.get_mut(..LOW_WIDTH * LOW_HEIGHT);
        pixels.unwrap_or_default().as_chunks_mut().0
    }

    /// The return of each of these is the number of pixels written.
    pub fn clear(&mut self, colour: u16) -> usize {
        if self.low {
            Canvas::new(self.low_rows_mut()).clear(colour)
        } else {
            Canvas::new(&mut self.memory[..]).clear(colour)
        }
    }

    pub fn fill_rect(&mut self, x: i32, y: i32, width: u32, height: u32, colour: u16) -> usize {
        if self.low {
            Canvas::new(self.low_rows_mut()).fill_rect(x, y, width, height, colour)
        } else {
            Canvas::new(&mut self.memory[..]).fill_rect(x, y, width, height, colour)
        }
    }

    pub fn text(&mut self, x: i32, y: i32, text: &str, scale: u32, colour: u16) -> usize {
        if self.low {
            Canvas::new(self.low_rows_mut()).text(x, y, text, scale, colour)
        } else {
            Canvas::new(&mut self.memory[..]).text(x, y, text, scale, colour)
        }
    }

    /// What goes to the panel.
    #[must_use]
    pub fn picture(&self) -> Picture<'_> {
        if self.low {
            Picture::low_rows(Self::low_rows(self.memory))
        } else {
            Picture::high(self.memory)
        }
    }

    /// Row `y` as the panel shows it, doubled for the low resolution.
    pub fn copy_row(&self, y: usize, out: &mut Row) {
        if !self.low {
            if let Some(from) = self.memory.get(y) {
                *out = *from;
            }
        } else if let Some(from) = Self::low_rows(self.memory).get(y / 2) {
            for (pair, &pixel) in out.as_chunks_mut::<2>().0.iter_mut().zip(from) {
                *pair = [pixel; 2];
            }
        }
    }
}
