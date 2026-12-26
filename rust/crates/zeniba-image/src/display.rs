//! The task on core 0 that owns the panel and the buttons. It runs the
//! compositor of `zeniba-ui`, and the rest of the system talks to it through
//! the channels here. DESIGN.md of `zeniba-ui` has the rules and the times.

use embassy_futures::select::{Either, select};
use embassy_sync::blocking_mutex::raw::CriticalSectionRawMutex;
use embassy_sync::channel::Channel;
use embassy_time::{Instant, Timer};
use static_cell::ConstStaticCell;
use zeniba_board::buttons::Buttons;
use zeniba_board::log;
use zeniba_board::panel::{Panel, WIDTH};
use zeniba_board::watchdog::{self, Party};
use zeniba_core::input::Micros;
use zeniba_core::{Error, ProcessId};
use zeniba_ui::{
    Frame, Input, Order, Rank, STRIP, Source, Strip, SystemNotice, SystemPage, SystemUi,
};

/// How often the watchdog hears from the loop while nothing happens.
const IDLE_MS: u64 = 20;

/// What the system asks of the display.
#[allow(
    dead_code,
    clippy::large_enum_variant,
    reason = "the supervisor will send the rest, and a page holds its texts"
)]
pub enum Command {
    Start(ProcessId),
    /// At `present`, and as the answer to [`Event::Pause`].
    Lend(ProcessId, Frame<'static>),
    /// The frame comes back as [`Event::Returned`] if it was lent.
    End(ProcessId),
    Show(SystemPage),
    Withdraw(Rank),
    /// The answer is [`Event::Notified`].
    Notify(Source, SystemNotice),
}

/// What the display asks or gives back. None of these may get lost.
#[allow(dead_code, reason = "the supervisor will read which process goes on")]
pub enum Event {
    /// Stop the process within 100 ms and lend its frame.
    Pause(ProcessId),
    Resume(ProcessId, Frame<'static>),
    /// A lent frame that will not be shown: its process has ended, or was not
    /// the foreground process.
    Returned(Frame<'static>),
    Notified(Source, Result<(), Error>),
}

/// The task takes these between two sends.
pub static COMMANDS: Channel<CriticalSectionRawMutex, Command, 4> = Channel::new();
/// The task waits while it is full. So whoever sends commands reads these too.
pub static EVENTS: Channel<CriticalSectionRawMutex, Event, 4> = Channel::new();
/// Button events, answers of pages and HOME. One that finds this full is lost.
pub static INPUT: Channel<CriticalSectionRawMutex, Input, 8> = Channel::new();

/// 40 rows in SRAM, for notices and pages.
static STRIP_ROWS: ConstStaticCell<Strip> = ConstStaticCell::new([[0; WIDTH]; STRIP]);

/// The compositor, with `saved` rows if there is memory for them. It can be
/// made once.
pub fn compositor(saved: Option<&'static mut Strip>) -> SystemUi<'static> {
    SystemUi::new(STRIP_ROWS.take(), saved)
}

fn now() -> Micros {
    Micros(Instant::now().as_micros())
}

/// Carries out one command. Returns what to tell the system.
fn take(ui: &mut SystemUi<'static>, command: Command) -> Option<Event> {
    match command {
        Command::Start(id) => {
            if ui.start(id).is_err() {
                log!("display: a process is there already");
            }
            None
        }
        Command::Lend(id, frame) => ui.lend(id, frame).err().map(Event::Returned),
        Command::End(id) => ui.end(id).map(Event::Returned),
        Command::Show(page) => {
            if ui.show_page(page).is_err() {
                log!("display: a page was refused");
            }
            None
        }
        Command::Withdraw(rank) => {
            ui.withdraw(rank);
            None
        }
        Command::Notify(source, notice) => {
            Some(Event::Notified(source, ui.notify(source, notice, now())))
        }
    }
}

/// Sends what is to be sent and hands out events. It never returns. One send
/// lasts at most 57 ms, the wait for the tearing signal included, and a flash
/// change can stretch it by 400 ms. So a command waits no longer than that, and
/// the loop beats far inside the limit of its party.
pub async fn run(mut panel: Panel, mut buttons: Buttons, mut ui: SystemUi<'static>) -> ! {
    loop {
        watchdog::beat(Party::Shell);
        // Commands first, so that what was said before the first send counts
        // for it.
        if let Ok(command) = COMMANDS.try_receive() {
            if let Some(event) = take(&mut ui, command) {
                EVENTS.send(event).await;
            }
            continue;
        }
        match ui.next(now()) {
            Some(Order::Send(job)) => {
                if let Some(picture) = job.picture() {
                    panel.send(&picture).await;
                    job.done(now());
                    continue;
                }
            }
            Some(Order::Pause(id)) => {
                EVENTS.send(Event::Pause(id)).await;
                continue;
            }
            Some(Order::Resume(id, frame)) => {
                EVENTS.send(Event::Resume(id, frame)).await;
                continue;
            }
            None => {}
        }
        let idle = Instant::now().as_micros() + IDLE_MS * 1_000;
        let until = ui.deadline().map_or(idle, |at| at.0.min(idle));
        let wake = select(buttons.next(), Timer::at(Instant::from_micros(until)));
        // Both of these may be dropped without a loss.
        if let Either::Second(Either::First(event)) =
            select(COMMANDS.ready_to_receive(), wake).await
        {
            log!(
                "button {:?} {:?} at {} us",
                event.button,
                event.edge,
                event.at.0
            );
            if let Some(input) = ui.button(event)
                && INPUT.try_send(input).is_err()
            {
                log!("display: an input was lost");
            }
        }
    }
}
