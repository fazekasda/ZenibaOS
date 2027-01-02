//! The task on core 0 that owns the panel and the buttons. It runs the
//! compositor of `zeniba-ui`, and the rest of the system talks to it through
//! the channels here. DESIGN.md of `zeniba-ui` has the rules and the times.

use embassy_futures::select::{Either, select};
use embassy_sync::blocking_mutex::raw::CriticalSectionRawMutex;
use embassy_sync::channel::Channel;
use embassy_time::{Instant, Timer};
use static_cell::{ConstStaticCell, StaticCell};
use zeniba_board::buttons::Buttons;
use zeniba_board::log;
use zeniba_board::panel::{Panel, WIDTH};
use zeniba_board::watchdog::{self, Party};
use zeniba_core::input::Micros;
use zeniba_ui::{
    Command, Delivery, Event, Gate, Input, Order, Releases, STRIP, Source, Strip, SystemUi,
    carry_out, deliver,
};

/// How often the watchdog hears from the loop while nothing happens.
const IDLE_MS: u64 = 20;

/// The task takes these between two sends. Never await a send here without
/// receiving [`EVENTS`] at the same time: the task may be waiting to hand out an
/// event, and then takes no command.
pub static COMMANDS: Channel<CriticalSectionRawMutex, Command<'static>, 4> = Channel::new();
/// The task waits while it is full, so it loses nothing.
pub static EVENTS: Channel<CriticalSectionRawMutex, Event<'static>, 4> = Channel::new();
/// Button events of the app and HOME. One that finds this full is lost, except a
/// release, which the task sends later.
pub static INPUT: Channel<CriticalSectionRawMutex, Input, 8> = Channel::new();

/// The limits of the notices of the two background slots. Whoever sends a
/// [`Command::Notify`] of one takes it here first.
pub static GATES: [Gate; 2] = [const { Gate::new() }; 2];

/// Says to the gates which notices have stopped waiting since the last call.
fn observe(ui: &SystemUi<'_>, waited: &mut [bool; 2]) {
    let sources = [Source::Background0, Source::Background1];
    for ((source, waited), gate) in sources.into_iter().zip(waited).zip(&GATES) {
        let waits = ui.waits(source);
        if *waited && !waits {
            gate.left();
        }
        *waited = waits;
    }
}

/// 40 rows in SRAM, for notices and pages.
static STRIP_ROWS: ConstStaticCell<Strip> = ConstStaticCell::new([[0; WIDTH]; STRIP]);

static UI: StaticCell<SystemUi<'static>> = StaticCell::new();

/// The compositor, with `saved` rows if there is memory for them. It can be
/// made once. It stays in its static and is lent: passed by value it was
/// copied twice to the stack of the display's interrupt level.
pub fn compositor(saved: Option<&'static mut Strip>) -> &'static mut SystemUi<'static> {
    UI.init_with(|| SystemUi::new(STRIP_ROWS.take(), saved))
}

fn now() -> Micros {
    Micros(Instant::now().as_micros())
}

/// Puts an input into [`INPUT`], if there is room, and a release later if not.
fn offer(releases: &mut Releases, input: Input) {
    if !releases.send(input, |input| INPUT.try_send(input).is_ok()) {
        log!("display: an input was lost");
    }
}

/// Sends what is to be sent and hands out events. It never returns. One send
/// lasts at most 57 ms, the wait for the tearing signal included, and a flash
/// change can stretch it by 400 ms. So a command waits no longer than that, and
/// the loop beats far inside the limit of its party.
pub async fn run(mut panel: Panel, mut buttons: Buttons, ui: &'static mut SystemUi<'static>) -> ! {
    let mut releases = Releases::new();
    let mut waited = [false; 2];
    watchdog::resume(Party::Screen);
    loop {
        watchdog::beat(Party::Screen);
        // After each command and each step of the compositor, as both come back
        // here.
        observe(ui, &mut waited);
        // What found no room goes as soon as there is some.
        releases.flush(|input| INPUT.try_send(input).is_ok());
        // Commands first, so that what was said before the first send counts
        // for it.
        if let Ok(command) = COMMANDS.try_receive() {
            let event = carry_out(ui, command, now());
            if let Some(event) = event {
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
            match ui.button(event).map(deliver) {
                Some(Delivery::Event(event)) => EVENTS.send(event).await,
                Some(Delivery::Input(input)) => offer(&mut releases, input),
                None => {}
            }
        }
    }
}
