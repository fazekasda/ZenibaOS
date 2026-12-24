//! The six buttons as they are now. RS22 adds debouncing and the key rules.

use embassy_rp::Peri;
use embassy_rp::gpio::{Input, Pull};

use crate::config;

/// The value is the bit in [`Snapshot`], as in V1.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Button {
    Down,
    Up,
    C,
    B,
    A,
    Home,
}

/// Which buttons were held at one moment.
#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
pub struct Snapshot(u8);

impl Snapshot {
    pub fn is_down(self, button: Button) -> bool {
        self.0 & (1 << button as u8) != 0
    }

    /// One bit for each button, set when held.
    pub fn bits(self) -> u8 {
        self.0
    }
}

pub struct Buttons([Input<'static>; 6]);

impl Buttons {
    pub fn new(
        down: Peri<'static, config::ButtonDownPin>,
        up: Peri<'static, config::ButtonUpPin>,
        c: Peri<'static, config::ButtonCPin>,
        b: Peri<'static, config::ButtonBPin>,
        a: Peri<'static, config::ButtonAPin>,
        home: Peri<'static, config::ButtonHomePin>,
    ) -> Self {
        // In the order of `Button`.
        Self([
            Input::new(down, Pull::Up),
            Input::new(up, Pull::Up),
            Input::new(c, Pull::Up),
            Input::new(b, Pull::Up),
            Input::new(a, Pull::Up),
            Input::new(home, Pull::Up),
        ])
    }

    pub fn read(&self) -> Snapshot {
        let bits = self
            .0
            .iter()
            .enumerate()
            .fold(0, |bits, (i, pin)| bits | (u8::from(pin.is_low()) << i));
        Snapshot(bits)
    }
}
