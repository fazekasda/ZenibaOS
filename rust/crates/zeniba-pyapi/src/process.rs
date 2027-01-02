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
/// The longest `every` of `zeniba.events` in ms, a little over two hours.
pub(crate) const EVERY_MAX: u32 = (1 << 23) - 1;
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
        /// Wakes the process for the next tick.
        timer: Option<TimerId>,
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

/// What the number of an object of `zeniba.events` holds, so that each keeps
/// its own time and there is no limit to how many there are. Only the second
/// part of `__next__` changes it, so a tick that the program has not taken
/// stays due.
///
/// | Bits | Contents |
/// | --- | --- |
/// | 0 to 31 | When the next tick is due, the low bits of the time in ms |
/// | 32 to 54 | `every` in ms, 0 for no ticks |
/// | 55 | The first tick has not come |
/// | 56 to 63 | Which object, 1 to 255 |
#[derive(Clone, Copy)]
pub(crate) struct Ticks {
    pub due: u32,
    pub every: u32,
    pub fresh: bool,
    pub id: u8,
}

impl Ticks {
    pub(crate) fn of(number: NonZeroU64) -> Self {
        let bits = number.get();
        Self {
            due: bits as u32,
            every: (bits >> 32) as u32 & EVERY_MAX,
            fresh: bits >> 55 & 1 != 0,
            id: (bits >> 56) as u8,
        }
    }

    pub(crate) fn number(self) -> NonZeroU64 {
        let bits = u64::from(self.id) << 56
            | u64::from(self.fresh) << 55
            | u64::from(self.every & EVERY_MAX) << 32
            | u64::from(self.due);
        // `id` is never 0.
        NonZeroU64::new(bits).unwrap_or(NonZeroU64::MIN)
    }

    /// Milliseconds until the next tick, 0 when it is due. `None` without
    /// ticks.
    fn left(self, now: u32) -> Option<u32> {
        let left = self.due.wrapping_sub(now);
        match (self.every, self.fresh) {
            (0, _) => None,
            (_, true) => Some(0),
            // Due at most half the range of the clock ago.
            _ => Some(if left > i32::MAX as u32 { 0 } else { left }),
        }
    }

    /// What the number becomes when the tick is taken at `now`. Ticks that
    /// nobody took do not pile up.
    fn after(self, now: u32) -> Self {
        let next = self.due.wrapping_add(self.every);
        let keeps = !self.fresh && now.wrapping_sub(self.due) < self.every;
        Self {
            due: if keeps {
                next
            } else {
                now.wrapping_add(self.every)
            },
            fresh: false,
            ..self
        }
    }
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
    /// The last event that the program took was a tick, so a button goes
    /// first when both are there.
    ticked: bool,
    /// What the number of the object becomes with the tick that is on its
    /// way.
    next_number: Option<NonZeroU64>,
    operations: u32,
    /// The objects that have been made.
    objects: u32,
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
            ticked: true,
            next_number: None,
            operations: 0,
            objects: 0,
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
        self.objects = self.objects.wrapping_add(1);
        let ticks = Ticks {
            due: 0,
            every,
            fresh: every > 0,
            id: (self.objects % 255) as u8 + 1,
        };
        ticks.number()
    }

    /// Notes a wait. There is room for the program's and for one of a call,
    /// and the runner takes out those that have ended.
    pub(crate) fn wait(&mut self, wait: Wait) {
        if let Some(free) = self.waits.iter_mut().find(|entry| entry.is_none()) {
            *free = Some(wait);
        }
    }

    pub(crate) fn close_events(&mut self, number: NonZeroU64) {
        let id = Ticks::of(number).id;
        for wait in self.waits.iter_mut().flatten() {
            if let Wait::Next {
                number: of, closed, ..
            } = wait
            {
                *closed |= Ticks::of(*of).id == id;
            }
        }
    }

    /// The number that the object gets when the event of this kind is taken.
    pub(crate) fn next_number(&self, kind: u16) -> Option<NonZeroU64> {
        self.next_number.filter(|_| kind == TICK)
    }

    /// The program has the event of this kind. With a tick, the number that
    /// its object has from now on, which a wait of the same object takes too.
    pub(crate) fn taken(&mut self, kind: u16) -> Option<NonZeroU64> {
        self.ticked = kind == TICK;
        if kind != TICK {
            self.pending = None;
            return None;
        }
        let next = self.next_number.take()?;
        let id = Ticks::of(next).id;
        for wait in self.waits.iter_mut().flatten() {
            if let Wait::Next { number, .. } = wait
                && Ticks::of(*number).id == id
            {
                *number = next;
            }
        }
        Some(next)
    }

    /// Cancels the waits, for a process that only runs `on_exit` from now on.
    pub(crate) fn drop_waits(&mut self, ipc: &mut Ipc<'_>) {
        for entry in &mut self.waits {
            if let Some(Wait::Next { timer, .. }) = entry.take() {
                cancel(ipc, timer);
            }
        }
    }

    /// The next event for the object with this number, if there is one: the
    /// kind and the button. A button and a due tick take turns. It is there
    /// until [`Self::taken`], so a wait that ends otherwise loses nothing.
    /// Without an event, `timer` is set for the next tick.
    pub(crate) fn next_event(
        &mut self,
        ipc: &mut Ipc<'_>,
        process: ProcessId,
        now: Time,
        number: NonZeroU64,
        timer: &mut Option<TimerId>,
    ) -> Option<(u16, u32)> {
        while self.pending.is_none() {
            let Ok(Some(event)) = ipc.events.take(process) else {
                break;
            };
            // Other kinds are for modules that are not there yet.
            if matches!(event.kind, BUTTON_PRESS | BUTTON_RELEASE) {
                self.pending = Some((event.kind, event.arg));
            }
        }
        let ticks = Ticks::of(number);
        let clock = now.0 as u32;
        let left = ticks.left(clock);
        if left == Some(0) && (self.pending.is_none() || !self.ticked) {
            self.next_number = Some(ticks.after(clock).number());
            return Some((TICK, 0));
        }
        if self.pending.is_none()
            && timer.is_none()
            && let Some(left) = left
        {
            *timer = ipc.timers.once(process, now, u64::from(left)).ok();
        }
        self.pending
    }
}

pub(crate) fn cancel(ipc: &mut Ipc<'_>, timer: Option<TimerId>) {
    if let Some(timer) = timer {
        let _ = ipc.timers.cancel(timer);
    }
}
