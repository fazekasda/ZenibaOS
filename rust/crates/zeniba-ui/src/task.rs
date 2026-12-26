//! What is said between the task that owns the compositor and the rest of the
//! system, and what a command does. The channels are in the image. `DESIGN.md`
//! has the rules.

use zeniba_core::input::Micros;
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
