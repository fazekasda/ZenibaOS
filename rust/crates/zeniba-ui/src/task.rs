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
    Show(SystemPage),
    Withdraw(Rank),
    /// The answer is [`Event::Notified`].
    Notify(Source, SystemNotice),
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
    /// The wearer answered the page of this rank.
    Answered(Rank, Answer),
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
pub fn carry_out<'m>(
    ui: &mut SystemUi<'m>,
    command: Command<'m>,
    now: Micros,
) -> Option<Event<'m>> {
    match command {
        Command::Start(id) => ui.start(id).err().map(|_| Event::StartRefused(id)),
        Command::Lend(id, frame) => ui.lend(id, frame).err().map(Event::Returned),
        Command::End(id) => ui.end(id).map(Event::Returned),
        Command::Show(page) => ui
            .show_page(page)
            .err()
            .map(|page| Event::ShowRefused(page.rank())),
        Command::Withdraw(rank) => {
            ui.withdraw(rank);
            None
        }
        Command::Notify(source, notice) => {
            Some(Event::Notified(source, ui.notify(source, notice, now)))
        }
    }
}

/// The releases that the input channel had no room for. Whoever sends inputs
/// keeps one of these, so that no button stays held for ever. A press may be
/// lost, and a release without a press changes nothing.
#[derive(Default)]
pub struct Releases {
    /// Oldest first, all `None` at the end. One place for each button.
    waiting: [Option<Input>; BUTTONS],
}

impl Releases {
    pub const fn new() -> Self {
        Self {
            waiting: [None; BUTTONS],
        }
    }

    /// Sends `input` behind what is kept. `send` says whether it took it.
    /// `false` when the input is lost.
    pub fn send(&mut self, input: Input, mut send: impl FnMut(Input) -> bool) -> bool {
        if self.flush(&mut send) && send(input) {
            return true;
        }
        if !matches!(
            input,
            Input::App(_, Action::Release) | Input::Home(Action::Release)
        ) {
            return false;
        }
        // A second release of a button that waits says nothing new.
        let free = self
            .waiting
            .iter_mut()
            .find(|kept| kept.is_none_or(|kept| kept == input));
        match free {
            Some(free) => {
                *free = Some(input);
                true
            }
            None => false,
        }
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

/// An answer of a page must arrive. A button event of the app or of HOME may be
/// lost when its reader is far behind.
pub fn deliver<'m>(input: Input) -> Delivery<'m> {
    match input {
        Input::Answer(rank, answer) => Delivery::Event(Event::Answered(rank, answer)),
        Input::App(..) | Input::Home(_) => Delivery::Input(input),
    }
}

#[cfg(test)]
mod tests;
