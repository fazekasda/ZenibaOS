//! What the modules and the runner of one process share. A module only notes
//! what is asked for; the runner does it with the [`Platform`] before and after
//! the program runs.
//!
//! [`Platform`]: crate::runner::Platform

use core::num::NonZeroU64;

use zeniba_core::{BUTTON_PRESS, BUTTON_RELEASE};
use zeniba_core::{Ipc, ProcessId, Time, TimerId};

/// Waits of the modules of one process at once: the program's and that of one
/// call.
pub(crate) const WAITS: usize = 2;
/// Objects of `zeniba.events` whose ticks go on at once. The one that was used
/// longest ago starts again.
const LOOPS: usize = 4;
/// The longest name of a folder.
const NAME: usize = 51;
/// Bytes of the title and of the text of a notice that are kept.
pub const NOTICE_TEXT: usize = 50;
/// The kind of the event that no poster sends.
pub(crate) const TICK: u16 = 3;

/// A text of the program, cut at a whole character.
#[derive(Clone, Copy)]
pub(crate) struct Short<const N: usize> {
    bytes: [u8; N],
    len: usize,
}

impl<const N: usize> Short<N> {
    pub(crate) const EMPTY: Self = Self {
        bytes: [0; N],
        len: 0,
    };

    pub(crate) fn new(text: &str) -> Self {
        let mut len = text.len().min(N);
        while !text.is_char_boundary(len) {
            len -= 1;
        }
        let mut short = Self::EMPTY;
        let from = text.as_bytes().get(..len);
        if let (Some(to), Some(from)) = (short.bytes.get_mut(..len), from) {
            to.copy_from_slice(from);
            short.len = len;
        }
        short
    }

    pub(crate) fn as_str(&self) -> &str {
        let bytes = self.bytes.get(..self.len).unwrap_or_default();
        core::str::from_utf8(bytes).unwrap_or_default()
    }
}

/// A wait of a module, which the runner ends.
#[derive(Clone, Copy)]
pub(crate) enum Wait {
    /// The next event of the object with this number, which has been closed
    /// since or not.
    Next {
        operation: u32,
        number: NonZeroU64,
        closed: bool,
    },
    Notify {
        operation: u32,
        title: Short<NOTICE_TEXT>,
        text: Short<NOTICE_TEXT>,
    },
}

impl Wait {
    pub(crate) fn operation(&self) -> u32 {
        match *self {
            Self::Next { operation, .. } | Self::Notify { operation, .. } => operation,
        }
    }
}

/// The ticks of one object of `zeniba.events`.
#[derive(Clone, Copy)]
struct Ticks {
    number: NonZeroU64,
    timer: Option<TimerId>,
    /// A tick has come that the program has not taken.
    due: bool,
    /// The object has been closed.
    closed: bool,
    used: u32,
}

/// The state of the modules of one process. A new process gets a new one.
pub struct ProcessState {
    /// The number of the function that runs when the process ends.
    pub on_exit: Option<u32>,
    /// The process has called `present` or taken an event.
    pub alive: bool,
    /// It is not a background process.
    pub(crate) foreground: bool,
    pub(crate) name: Short<NAME>,
    pub(crate) waits: [Option<Wait>; WAITS],
    /// The button event that is out of `Ipc` and that the program has not
    /// taken yet.
    pending: Option<(u16, u32)>,
    ticks: [Option<Ticks>; LOOPS],
    operations: u32,
    /// The objects that have been made.
    objects: u32,
    uses: u32,
}

impl ProcessState {
    pub(crate) const fn new() -> Self {
        Self {
            on_exit: None,
            alive: false,
            foreground: true,
            name: Short::EMPTY,
            waits: [None; WAITS],
            pending: None,
            ticks: [None; LOOPS],
            operations: 0,
            objects: 0,
            uses: 0,
        }
    }

    /// The number of a new operation that a function waits for.
    pub fn new_operation(&mut self) -> u32 {
        // The numbers of the files of the platform are above.
        self.operations = self.operations.wrapping_add(1) & 0x7FFF_FFFF;
        self.operations
    }

    /// The number of a new object of `zeniba.events` with a tick every
    /// `every` ms, 0 for none.
    pub(crate) fn new_events(&mut self, every: u32) -> NonZeroU64 {
        self.objects = self.objects.wrapping_add(1).max(1);
        let number = u64::from(self.objects) << 32 | u64::from(every);
        NonZeroU64::new(number).unwrap_or(NonZeroU64::MIN)
    }

    /// Notes a wait. There is room for the program's and for one of a call,
    /// and the runner takes out those that have ended.
    pub(crate) fn wait(&mut self, wait: Wait) {
        if let Some(free) = self.waits.iter_mut().find(|entry| entry.is_none()) {
            *free = Some(wait);
        }
    }

    pub(crate) fn close_events(&mut self, number: NonZeroU64) {
        let mut all = self.ticks.iter_mut().flatten();
        if let Some(ticks) = all.find(|ticks| ticks.number == number) {
            ticks.closed = true;
        }
        for wait in self.waits.iter_mut().flatten() {
            if let Wait::Next {
                number: of, closed, ..
            } = wait
            {
                *closed |= *of == number;
            }
        }
    }

    /// The program has the event of this kind that the object with this
    /// number got.
    pub(crate) fn taken(&mut self, number: NonZeroU64, kind: u16) {
        if kind != TICK {
            self.pending = None;
            return;
        }
        let mut all = self.ticks.iter_mut().flatten();
        if let Some(ticks) = all.find(|ticks| ticks.number == number) {
            ticks.due = false;
        }
    }

    /// Whether [`Self::drop_closed`] has something to do.
    pub(crate) fn has_closed(&self) -> bool {
        self.ticks.iter().flatten().any(|ticks| ticks.closed)
    }

    /// Cancels the timers of the closed objects.
    pub(crate) fn drop_closed(&mut self, ipc: &mut Ipc<'_>) {
        for entry in &mut self.ticks {
            if let Some(ticks) = entry.filter(|ticks| ticks.closed) {
                cancel(ipc, ticks.timer);
                *entry = None;
            }
        }
    }

    /// Cancels all ticks, for a process that only runs `on_exit` from now on.
    pub(crate) fn drop_ticks(&mut self, ipc: &mut Ipc<'_>) {
        for entry in &mut self.ticks {
            if let Some(ticks) = entry.take() {
                cancel(ipc, ticks.timer);
            }
        }
    }

    /// The next event for the object with this number, if there is one: the
    /// kind and the button. Buttons go before the tick. It is there until
    /// [`Self::taken`], so a wait that ends otherwise loses nothing.
    pub(crate) fn next_event(
        &mut self,
        ipc: &mut Ipc<'_>,
        process: ProcessId,
        now: Time,
        number: NonZeroU64,
    ) -> Option<(u16, u32)> {
        // The low half of the number, as `new_events` made it.
        let every = u64::from(number.get() as u32);
        self.uses = self.uses.wrapping_add(1);
        let uses = self.uses;
        let ticks = self.ticks_of(ipc, number, every > 0);
        ticks.used = uses;
        if every > 0 && ticks.timer.is_none() {
            ticks.timer = ipc.timers.every(process, now, every).ok();
        }
        if ticks
            .timer
            .is_some_and(|timer| ipc.timers.take(timer) == Ok(true))
        {
            ticks.due = true;
        }
        let tick = ticks.due.then_some((TICK, 0));
        while self.pending.is_none() {
            let Ok(Some(event)) = ipc.events.take(process) else {
                break;
            };
            // Other kinds are for modules that are not there yet.
            if matches!(event.kind, BUTTON_PRESS | BUTTON_RELEASE) {
                self.pending = Some((event.kind, event.arg));
            }
        }
        self.pending.or(tick)
    }

    /// The entry of `number`, made if there is none, with a first tick at once.
    fn ticks_of(&mut self, ipc: &mut Ipc<'_>, number: NonZeroU64, tick: bool) -> &mut Ticks {
        let of_number = |entry: &Option<Ticks>| entry.is_some_and(|t| t.number == number);
        let at = self.ticks.iter().position(of_number).unwrap_or_else(|| {
            // A free entry counts as used longest ago.
            let ages = self.ticks.iter().map(|entry| entry.map_or(0, |t| t.used));
            let oldest = ages.enumerate().min_by_key(|&(_, used)| used);
            oldest.map_or(0, |(at, _)| at)
        });
        let [first, rest @ ..] = &mut self.ticks;
        let entry = match at.checked_sub(1).and_then(|at| rest.get_mut(at)) {
            Some(entry) => entry,
            None => first,
        };
        if let Some(old) = entry.filter(|old| old.number != number) {
            cancel(ipc, old.timer);
            *entry = None;
        }
        entry.get_or_insert(Ticks {
            number,
            timer: None,
            due: tick,
            closed: false,
            used: 0,
        })
    }
}

fn cancel(ipc: &mut Ipc<'_>, timer: Option<TimerId>) {
    if let Some(timer) = timer {
        let _ = ipc.timers.cancel(timer);
    }
}
