//! The six buttons. An interrupt handler takes each edge and its time, and
//! [`Buttons::next`] hands out the debounced events. The rules are in
//! [`zeniba_core::input`], how this board feeds them is in DESIGN.md.

use embassy_futures::select::select;
use embassy_rp::gpio::{Input, Pull};
use embassy_rp::interrupt::typelevel::{Handler, IO_IRQ_BANK0, Interrupt};
use embassy_rp::{Peri, pac};
use embassy_sync::blocking_mutex::Mutex;
use embassy_sync::blocking_mutex::raw::CriticalSectionRawMutex;
use embassy_sync::signal::Signal;
use embassy_time::{Instant, Timer};
pub use zeniba_core::input::{Button, ButtonEvent, ButtonSet, Edge, Micros};
use zeniba_core::input::{Debouncer, Latched};

use crate::config;

/// The atomic alias that sets bits (RP2350 data sheet, atomic register access).
/// Other users change their own bits of the same registers.
const SET_ALIAS: usize = 0x2000;
/// Time for the pull-ups to charge the pins before the first read.
const PULL_UP_US: u32 = 50;

static DEBOUNCER: Mutex<CriticalSectionRawMutex, Option<Debouncer>> = Mutex::new(None);
/// The handler saw an edge.
static EDGE: Signal<CriticalSectionRawMutex, ()> = Signal::new();

pub(crate) fn now() -> Micros {
    Micros(Instant::now().as_micros())
}

/// Takes the edges that came while core 0's interrupts were off, as in a flash
/// change. `start` was read with them off already, and they are still off.
///
/// Only the latches that are set now can be that old. A pin without one did not
/// change, and every later edge has its interrupt on time.
pub(crate) fn take_late_edges(start: Micros) {
    handle(Some(start));
}

/// Services the latches and wakes the receiver if there was one.
fn handle(unseen: Option<Micros>) {
    DEBOUNCER.lock(|debouncer| {
        if let Some(debouncer) = debouncer
            && service_all(debouncer, unseen)
        {
            EDGE.signal(());
        }
    });
}

/// The pins of `config`, in the order of [`Button::ALL`].
fn pins() -> impl Iterator<Item = (Button, usize)> {
    Button::ALL.into_iter().zip(config::BUTTON_PINS)
}

/// The edge latches of a pin, or `None`.
fn latches(pin: usize) -> Option<Latched> {
    let latched = pac::IO_BANK0.intr(pin / 8).read();
    match (latched.edge_low(pin % 8), latched.edge_high(pin % 8)) {
        (true, true) => Some(Latched::Several),
        // The buttons pull the pin low.
        (true, false) => Some(Latched::One(Edge::Press)),
        (false, true) => Some(Latched::One(Edge::Release)),
        (false, false) => None,
    }
}

/// Clears the latches that were read, and no other.
fn acknowledge(pin: usize, found: Latched) {
    pac::IO_BANK0.intr(pin / 8).write(|w| {
        w.set_edge_low(pin % 8, found != Latched::One(Edge::Release));
        w.set_edge_high(pin % 8, found != Latched::One(Edge::Press));
    });
}

fn is_down(pin: usize) -> bool {
    pac::SIO.gpio_in(0).read() & (1 << pin) == 0
}

/// Passes the latches of one pin on: read them, clear them, read the level and
/// the time, read them again. A latch that is set again means further changes
/// that the level may hide. It stays for the next run of the handler. Returns
/// whether there was anything.
fn service(debouncer: &mut Debouncer, button: Button, pin: usize, unseen: Option<Micros>) -> bool {
    let Some(found) = latches(pin) else {
        return false;
    };
    acknowledge(pin, found);
    let down = is_down(pin);
    let at = now();
    let found = if latches(pin).is_some() {
        Latched::Several
    } else {
        found
    };
    debouncer.edge(button, found, down, at, unseen);
    true
}

fn service_all(debouncer: &mut Debouncer, unseen: Option<Micros>) -> bool {
    pins().fold(false, |any, (button, pin)| {
        service(debouncer, button, pin, unseen) | any
    })
}

/// The part of `IO_IRQ_BANK0` for the button pins, see `crate::irq`.
///
/// It runs from flash. While the flash is busy, the flash service has
/// interrupts off and another vector table, so it cannot run then.
pub(crate) struct Edges;

impl Handler<IO_IRQ_BANK0> for Edges {
    unsafe fn on_interrupt() {
        // The bank also carries the tearing signal of every frame.
        if pins().all(|(_, pin)| latches(pin).is_none()) {
            return;
        }
        handle(None);
    }
}

pub struct Buttons {
    /// Held so that the pins stay inputs with their pull-ups.
    _pins: [Input<'static>; 6],
}

impl Buttons {
    /// Sets up the pins and their interrupt. Buttons held now count as held,
    /// without a press.
    ///
    /// The interrupt is enabled on the core that runs this. Call it on core 0:
    /// only its flash changes tell what the handler could not see.
    pub fn new(
        down: Peri<'static, config::ButtonDownPin>,
        up: Peri<'static, config::ButtonUpPin>,
        c: Peri<'static, config::ButtonCPin>,
        b: Peri<'static, config::ButtonBPin>,
        a: Peri<'static, config::ButtonAPin>,
        home: Peri<'static, config::ButtonHomePin>,
    ) -> Self {
        let inputs = [
            Input::new(down, Pull::Up),
            Input::new(up, Pull::Up),
            Input::new(c, Pull::Up),
            Input::new(b, Pull::Up),
            Input::new(a, Pull::Up),
            Input::new(home, Pull::Up),
        ];
        cortex_m::asm::delay(config::SYS_HZ / 1_000_000 * PULL_UP_US);
        let core = pac::SIO.cpuid().read() as usize;
        DEBOUNCER.lock(|debouncer| {
            for (_, pin) in pins() {
                acknowledge(pin, Latched::Several);
                let register = pac::IO_BANK0.int_proc(core).inte(pin / 8);
                let mut edges = pac::io::regs::Int::default();
                edges.set_edge_low(pin % 8, true);
                edges.set_edge_high(pin % 8, true);
                let set = (register.as_ptr() as usize + SET_ALIAS) as *mut u32;
                // SAFETY: the set alias of an enable register of IO_BANK0,
                // where only the bits of this pin are written.
                unsafe { set.write_volatile(edges.0) };
            }
            let held = pins()
                .filter(|&(_, pin)| is_down(pin))
                .fold(ButtonSet::EMPTY, |set, (button, _)| set.with(button));
            *debouncer = Some(Debouncer::new(held, now()));
        });
        // SAFETY: the handler is bound, and its state is ready.
        unsafe { IO_IRQ_BANK0::enable() };
        Self { _pins: inputs }
    }

    /// The next press or release. It sleeps while nothing happens. A dropped
    /// future loses nothing.
    pub async fn next(&mut self) -> ButtonEvent {
        loop {
            let (event, deadline) = DEBOUNCER.lock(|debouncer| {
                let Some(debouncer) = debouncer else {
                    return (None, None);
                };
                look(debouncer);
                (debouncer.next(), debouncer.deadline())
            });
            if let Some(event) = event {
                return event;
            }
            match deadline {
                Some(at) => {
                    select(EDGE.wait(), Timer::at(Instant::from_micros(at.0))).await;
                }
                None => EDGE.wait().await,
            }
        }
    }
}

/// Looks at the pins, to accept the levels that have lasted. Interrupts are off.
///
/// Pending latches first, then the pins, the time and the latches again. A pin
/// with a latch by then changed somewhere in between: it is left to the handler,
/// which runs right after with a later time.
fn look(debouncer: &mut Debouncer) {
    service_all(debouncer, None);
    let down = Button::ALL.into_iter().zip(config::BUTTON_PINS).fold(
        ButtonSet::EMPTY,
        |set, (button, pin)| {
            if is_down(pin) { set.with(button) } else { set }
        },
    );
    let at = now();
    for (button, pin) in pins() {
        if latches(pin).is_none() {
            debouncer.level(button, down.contains(button), at);
        }
    }
}
