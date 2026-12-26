//! Buttons: debouncing, repeat and who gets an event.
//!
//! No clock and no hardware: the caller passes levels and times in. The rules
//! of the debouncer are those of `experiment/board-services/include/zb_buttons.h`.

mod debounce;
mod repeat;
mod route;

pub use debounce::{Debouncer, Latched, QUEUE, SETTLE_US};
pub use repeat::{REPEAT_DELAY_US, REPEAT_US, Repeats};
pub use route::{Action, AppButton, Focus, Routed, Router};

/// Microseconds since the badge started. 64 bits, so that it never wraps.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, PartialOrd, Ord)]
pub struct Micros(pub u64);

impl Micros {
    pub(crate) fn after(self, us: u64) -> Self {
        Self(self.0.saturating_add(us))
    }

    pub(crate) fn since(self, earlier: Self) -> u64 {
        self.0.saturating_sub(earlier.0)
    }
}

/// The value is the bit in [`ButtonSet`], as in V1.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Button {
    Down,
    Up,
    C,
    B,
    A,
    Home,
}

/// How many buttons there are.
pub const BUTTONS: usize = 6;

impl Button {
    /// All buttons, in the order of their bits.
    pub const ALL: [Self; BUTTONS] = [Self::Down, Self::Up, Self::C, Self::B, Self::A, Self::Home];
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct ButtonSet(u8);

impl ButtonSet {
    pub const EMPTY: Self = Self(0);

    pub fn of(buttons: &[Button]) -> Self {
        buttons
            .iter()
            .fold(Self::EMPTY, |set, &button| set.with(button))
    }

    #[must_use]
    pub fn with(self, button: Button) -> Self {
        Self(self.0 | (1 << button as u8))
    }

    pub fn contains(self, button: Button) -> bool {
        self.0 & (1 << button as u8) != 0
    }

    /// One bit for each button.
    pub fn bits(self) -> u8 {
        self.0
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Edge {
    Press,
    Release,
}

/// A debounced press or release, with the time of its edge.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ButtonEvent {
    pub button: Button,
    pub edge: Edge,
    pub at: Micros,
}
