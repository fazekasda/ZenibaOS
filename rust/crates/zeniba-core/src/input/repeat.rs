//! Repeated presses of a held button, for receivers that ask.

use super::{BUTTONS, Button, ButtonEvent, ButtonSet, Edge, Micros};

/// From the press to the first repeat, and between two repeats. The values of
/// V1's launcher (`experiment/launcher/zeniba_shell.py`): a tap ends well
/// before the first, and about eight a second is slow enough to stop on a row.
pub const REPEAT_DELAY_US: u64 = 400_000;
pub const REPEAT_US: u64 = 120_000;

/// Which held buttons repeat next, and when.
#[derive(Default)]
pub struct Repeats {
    wanted: ButtonSet,
    next: [Option<Micros>; BUTTONS],
}

impl Repeats {
    pub fn new(wanted: ButtonSet) -> Self {
        Self {
            wanted,
            next: [None; BUTTONS],
        }
    }

    /// Changes which buttons repeat. A button that is held already starts to
    /// repeat only after its next press.
    pub fn want(&mut self, wanted: ButtonSet) {
        self.wanted = wanted;
        for (button, next) in Button::ALL.into_iter().zip(&mut self.next) {
            if !wanted.contains(button) {
                *next = None;
            }
        }
    }

    /// Takes each event of the receiver.
    pub fn event(&mut self, event: ButtonEvent) {
        if let Some(next) = self.next.get_mut(event.button as usize) {
            *next = (event.edge == Edge::Press && self.wanted.contains(event.button))
                .then(|| event.at.after(REPEAT_DELAY_US));
        }
    }

    /// A button whose repeat is due, one for each call. A receiver that is late
    /// gets one repeat and not all it missed.
    pub fn due(&mut self, now: Micros) -> Option<Button> {
        let (button, next) = Button::ALL
            .into_iter()
            .zip(&mut self.next)
            .find(|(_, next)| next.is_some_and(|at| at <= now))?;
        *next = Some(now.after(REPEAT_US));
        Some(button)
    }

    /// When [`Repeats::due`] has something next.
    pub fn deadline(&self) -> Option<Micros> {
        self.next.iter().flatten().copied().min()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn event(button: Button, edge: Edge, at: u64) -> ButtonEvent {
        ButtonEvent {
            button,
            edge,
            at: Micros(at),
        }
    }

    #[test]
    fn delay_period_and_release() {
        let mut repeats = Repeats::new(ButtonSet::of(&[Button::Down]));
        repeats.event(event(Button::Down, Edge::Press, 1_000));
        let first = 1_000 + REPEAT_DELAY_US;
        assert_eq!(repeats.deadline(), Some(Micros(first)));
        assert_eq!(repeats.due(Micros(first - 1)), None);
        assert_eq!(repeats.due(Micros(first)), Some(Button::Down));
        assert_eq!(repeats.due(Micros(first)), None);
        assert_eq!(repeats.deadline(), Some(Micros(first + REPEAT_US)));
        // Late by many periods: one repeat.
        assert_eq!(
            repeats.due(Micros(first + 10 * REPEAT_US)),
            Some(Button::Down)
        );
        assert_eq!(repeats.due(Micros(first + 10 * REPEAT_US)), None);
        repeats.event(event(Button::Down, Edge::Release, 9_000_000));
        assert_eq!(repeats.deadline(), None);
    }

    #[test]
    fn only_what_was_asked_for() {
        let mut repeats = Repeats::new(ButtonSet::of(&[Button::Up]));
        repeats.event(event(Button::A, Edge::Press, 0));
        assert_eq!(repeats.deadline(), None);
        repeats.event(event(Button::Up, Edge::Press, 0));
        repeats.want(ButtonSet::EMPTY);
        assert_eq!(repeats.deadline(), None);
        repeats.want(ButtonSet::of(&[Button::Up]));
        assert_eq!(repeats.deadline(), None);
    }

    #[test]
    fn held_longer_than_32_bits_of_microseconds() {
        let mut repeats = Repeats::new(ButtonSet::of(&[Button::Up]));
        repeats.event(event(Button::Up, Edge::Press, 0));
        let hours = 3 * 60 * 60 * 1_000_000;
        assert_eq!(repeats.due(Micros(hours)), Some(Button::Up));
        assert_eq!(repeats.deadline(), Some(Micros(hours + REPEAT_US)));
    }
}
