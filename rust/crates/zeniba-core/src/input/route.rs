//! Who gets an event: whoever got the press gets the release. HOME always goes
//! to the system.

use super::{BUTTONS, Button, ButtonEvent, Edge};

/// The buttons an app can get. HOME is not one of them.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AppButton {
    Down,
    Up,
    C,
    B,
    A,
}

impl AppButton {
    pub fn of(button: Button) -> Option<Self> {
        match button {
            Button::Down => Some(Self::Down),
            Button::Up => Some(Self::Up),
            Button::C => Some(Self::C),
            Button::B => Some(Self::B),
            Button::A => Some(Self::A),
            Button::Home => None,
        }
    }
}

/// Who has the screen: an app (with or without a notice over it) or a system
/// page.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Focus {
    App,
    System,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Action {
    Press,
    Release,
    Repeat,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Routed {
    App(AppButton, Action),
    System(Button, Action),
}

fn to(owner: Focus, button: Button, action: Action) -> Routed {
    match (owner, AppButton::of(button)) {
        (Focus::App, Some(app)) => Routed::App(app, action),
        _ => Routed::System(button, action),
    }
}

/// Remembers who got each press that is still held.
#[derive(Default)]
pub struct Router {
    owner: [Option<Focus>; BUTTONS],
}

impl Router {
    pub const fn new() -> Self {
        Self {
            owner: [None; BUTTONS],
        }
    }

    /// Where the event goes, `focus` being who has the screen now. A release
    /// whose press nobody got goes nowhere.
    pub fn route(&mut self, event: ButtonEvent, focus: Focus) -> Option<Routed> {
        let owner = self.owner.get_mut(event.button as usize)?;
        match event.edge {
            Edge::Press => {
                let new = if event.button == Button::Home {
                    Focus::System
                } else {
                    focus
                };
                *owner = Some(new);
                Some(to(new, event.button, Action::Press))
            }
            Edge::Release => Some(to(owner.take()?, event.button, Action::Release)),
        }
    }

    /// Where a repeat goes. Nowhere if the one who got the press no longer has
    /// the screen.
    pub fn repeat(&self, button: Button, focus: Focus) -> Option<Routed> {
        let owner = (*self.owner.get(button as usize)?)?;
        (owner == focus || button == Button::Home).then(|| to(owner, button, Action::Repeat))
    }

    /// The app has ended or was replaced: the releases of its presses go
    /// nowhere, so that the next app gets none.
    pub fn end_app(&mut self) {
        for owner in &mut self.owner {
            if *owner == Some(Focus::App) {
                *owner = None;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::input::Micros;

    fn event(button: Button, edge: Edge) -> ButtonEvent {
        ButtonEvent {
            button,
            edge,
            at: Micros(0),
        }
    }

    #[test]
    fn home_never_reaches_an_app() {
        let mut router = Router::new();
        assert_eq!(
            router.route(event(Button::Home, Edge::Press), Focus::App),
            Some(Routed::System(Button::Home, Action::Press))
        );
        assert_eq!(
            router.repeat(Button::Home, Focus::App),
            Some(Routed::System(Button::Home, Action::Repeat))
        );
        assert_eq!(
            router.route(event(Button::Home, Edge::Release), Focus::App),
            Some(Routed::System(Button::Home, Action::Release))
        );
    }

    #[test]
    fn release_follows_the_press() {
        let mut router = Router::new();
        // Pressed for the app, released while a page is up.
        router.route(event(Button::A, Edge::Press), Focus::App);
        assert_eq!(router.repeat(Button::A, Focus::System), None);
        assert_eq!(
            router.route(event(Button::A, Edge::Release), Focus::System),
            Some(Routed::App(AppButton::A, Action::Release))
        );
        // Pressed for a page, released when the app has the screen again.
        router.route(event(Button::B, Edge::Press), Focus::System);
        assert_eq!(router.repeat(Button::B, Focus::App), None);
        assert_eq!(
            router.route(event(Button::B, Edge::Release), Focus::App),
            Some(Routed::System(Button::B, Action::Release))
        );
    }

    #[test]
    fn no_release_without_a_press() {
        let mut router = Router::new();
        assert_eq!(
            router.route(event(Button::C, Edge::Release), Focus::App),
            None
        );
        router.route(event(Button::C, Edge::Press), Focus::App);
        router.route(event(Button::Up, Edge::Press), Focus::System);
        router.end_app();
        assert_eq!(router.repeat(Button::C, Focus::App), None);
        assert_eq!(
            router.route(event(Button::C, Edge::Release), Focus::App),
            None
        );
        assert!(
            router
                .route(event(Button::Up, Edge::Release), Focus::App)
                .is_some()
        );
    }
}
