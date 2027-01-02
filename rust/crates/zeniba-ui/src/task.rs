//! What is said between the task that owns the compositor and the rest of the
//! system, and what a command does. The channels are in the image. `DESIGN.md`
//! has the rules.

use zeniba_core::input::{Action, BUTTONS, Micros};
use zeniba_core::{Error, ProcessId};

use crate::compositor::{Answer, Input, Page as _, Rank};
use crate::frame::Frame;
use crate::notices::Source;
use crate::pages::{SystemNotice, SystemPage, SystemUi};

/// What the system asks of the display.
#[allow(
    clippy::large_enum_variant,
    reason = "no allocator: a page holds its texts"
)]
pub enum Command<'m> {
    /// A new foreground process.
    Start(ProcessId),
    /// At `present`, and as the answer to [`Event::Pause`].
    Lend(ProcessId, Frame<'m>),
    /// The frame comes back as [`Event::Returned`] if it was lent.
    End(ProcessId),
    /// With the number that its answer names.
    Show(SystemPage, u32),
    Withdraw(Rank),
    /// With the time for its limits: that of [`crate::Gate::take`], or now.
    /// The answer is [`Event::Notified`].
    Notify(Source, SystemNotice, Micros),
}

/// What the display asks, answers or gives back. None of these may get lost.
pub enum Event<'m> {
    /// Stop the process within 100 ms and lend its frame.
    Pause(ProcessId),
    Resume(ProcessId, Frame<'m>),
    /// A lent frame that will not be shown: its process has ended, or was not
    /// the foreground process.
    Returned(Frame<'m>),
    Notified(Source, Result<(), Error>),
    /// The wearer answered the page of this rank, which was shown with this
    /// number.
    Answered(Rank, u32, Answer),
    /// A page was not taken: one of its rank is up, or it says that a process
    /// does not respond and there is none.
    ShowRefused(Rank),
    /// Another process is in the foreground.
    StartRefused(ProcessId),
}

/// Where an input goes.
pub enum Delivery<'m> {
    /// Over the event channel, which loses nothing.
    Event(Event<'m>),
    /// Over the input channel, which may drop it.
    Input(Input),
}

/// Carries out one command. Returns what to tell the system.
pub fn carry_out<'m>(ui: &mut SystemUi<'m>, command: Command<'m>) -> Option<Event<'m>> {
    match command {
        Command::Start(id) => ui.start(id).err().map(|_| Event::StartRefused(id)),
        Command::Lend(id, frame) => ui.lend(id, frame).err().map(Event::Returned),
        Command::End(id) => ui.end(id).map(Event::Returned),
        Command::Show(page, serial) => ui
            .show_tagged(page, serial)
            .err()
            .map(|page| Event::ShowRefused(page.rank())),
        Command::Withdraw(rank) => {
            ui.withdraw(rank);
            None
        }
        Command::Notify(source, notice, at) => {
            Some(Event::Notified(source, ui.notify(source, notice, at)))
        }
    }
}

/// The releases and the press of HOME that the input channel had no room for.
/// Whoever sends inputs keeps one of these, so that no button stays held for
/// ever and HOME is not lost. A release arrives if and only if its press did,
/// except when the app ended while the button was held, and any other press may
/// be lost.
#[derive(Default)]
pub struct Releases {
    /// Oldest first, all `None` at the end. One place for the release of each
    /// button of an app, and three for HOME: the release of a press that has
    /// arrived, a press and its release.
    waiting: [Option<Input>; BUTTONS + 2],
    /// Whether the press of each button that is held has been sent or is
    /// kept. Only then is its release worth sending.
    down: [bool; BUTTONS],
}

impl Releases {
    pub const fn new() -> Self {
        Self {
            waiting: [None; BUTTONS + 2],
            down: [false; BUTTONS],
        }
    }

    /// Sends `input` behind what is kept. `send` says whether it took it.
    /// `false` when the input is lost.
    pub fn send(&mut self, input: Input, mut send: impl FnMut(Input) -> bool) -> bool {
        // HOME has the place behind the buttons of an app.
        let (button, action) = match input {
            Input::App(_, button, action) => (button as usize, action),
            Input::Home(_, action) => (BUTTONS - 1, action),
            Input::Answer(..) => return self.flush(&mut send) && send(input),
        };
        let Some(down) = self.down.get(button).copied() else {
            return false;
        };
        // The release of a press that was lost is dropped. It must not take
        // the place of the release of an older press, which may be kept.
        if action == Action::Release && !down {
            return false;
        }
        let sent = self.flush(&mut send) && send(input);
        let there = sent
            || match (input, action) {
                (_, Action::Release) => self.keep(input),
                // A press of HOME that names nobody ends nothing, so it must
                // not push out one that names an app.
                (Input::Home(Some(_), _), Action::Press) => {
                    self.forget_home_press();
                    self.keep(input)
                }
                _ => false,
            };
        match action {
            Action::Press => self.set_down(button, there),
            Action::Release => self.set_down(button, false),
            Action::Repeat => {}
        }
        there
    }

    fn set_down(&mut self, button: usize, down: bool) {
        if let Some(held) = self.down.get_mut(button) {
            *held = down;
        }
    }

    fn keep(&mut self, input: Input) -> bool {
        let free = self.waiting.iter_mut().find(|kept| kept.is_none());
        free.map(|free| *free = Some(input)).is_some()
    }

    /// Takes out a press of HOME that waits, and its release. A newer press is
    /// of what the wearer saw later. A release in front of the kept press
    /// stays: its press has arrived.
    fn forget_home_press(&mut self) {
        let mut left = [None; BUTTONS + 2];
        let mut places = left.iter_mut();
        let mut gone = false;
        for &kept in self.waiting.iter().flatten() {
            gone |= matches!(kept, Input::Home(_, Action::Press));
            if !(gone && matches!(kept, Input::Home(..)))
                && let Some(place) = places.next()
            {
                *place = Some(kept);
            }
        }
        self.waiting = left;
    }

    /// Sends what is kept, as far as there is room. `true` when nothing is
    /// left.
    pub fn flush(&mut self, mut send: impl FnMut(Input) -> bool) -> bool {
        while let Some(Some(first)) = self.waiting.first() {
            if !send(*first) {
                return false;
            }
            self.waiting.rotate_left(1);
            if let Some(last) = self.waiting.last_mut() {
                *last = None;
            }
        }
        true
    }
}

/// Whether a press of HOME that names `saw` ends the app, with `front` in
/// front and `last` the last one that was: the app that the wearer saw, if it
/// is still there, or if it has just ended with nothing after it, as a HOME in
/// the last slice of a failing app is to leave it. A HOME that saw no app ends
/// nothing, whatever came since.
pub fn home_ends(
    saw: Option<ProcessId>,
    front: Option<ProcessId>,
    last: Option<ProcessId>,
) -> bool {
    saw.is_some() && (saw == front || (front.is_none() && saw == last))
}

/// An answer of a page must arrive. A button event of the app or of HOME goes
/// through the input channel, which may lose some presses when its reader is
/// far behind ([`Releases`]).
pub fn deliver<'m>(input: Input) -> Delivery<'m> {
    match input {
        Input::Answer(rank, serial, answer) => {
            Delivery::Event(Event::Answered(rank, serial, answer))
        }
        Input::App(..) | Input::Home(..) => Delivery::Input(input),
    }
}

#[cfg(test)]
mod tests;
