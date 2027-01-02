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
    /// The next event of the object that the waiting frame keeps. Its number,
    /// and whether it has been closed, are read from it each time.
    Next {
        operation: u32,
        /// Wakes the process for the next tick, and the time in [`Ticks::due`]
        /// that it was set for.
        timer: Option<(TimerId, u32)>,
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
/// stays due, and a close makes it 0.
///
/// | Bits | Contents |
/// | --- | --- |
/// | 0 to 31 | When the next tick is due, the low bits of the time in ms |
/// | 32 to 54 | `every` in ms, 0 for no ticks |
/// | 55 | The first tick has not come |
/// | 63 | Set, so that the number is not that of a closed handle |
#[derive(Clone, Copy)]
pub(crate) struct Ticks {
    pub due: u32,
    pub every: u32,
    pub fresh: bool,
}

impl Ticks {
    pub(crate) fn of(number: NonZeroU64) -> Self {
        let bits = number.get();
        Self {
            due: bits as u32,
            every: (bits >> 32) as u32 & EVERY_MAX,
            fresh: bits >> 55 & 1 != 0,
        }
    }

    pub(crate) fn number(self) -> NonZeroU64 {
        let bits = u64::from(self.fresh) << 55
            | u64::from(self.every & EVERY_MAX) << 32
            | u64::from(self.due);
        NonZeroU64::MIN.saturating_add((1 << 63 | bits) - 1)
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

    /// What the number becomes when the tick is taken at `now`. The first
    /// tick sets the rhythm. Ticks that nobody took are skipped, so the next
    /// one is the next in the rhythm after `now`.
    fn after(self, now: u32) -> Self {
        let due = if self.fresh {
            now.wrapping_add(self.every)
        } else {
            // Due at `now` or before, by less than half the range.
            let late = now.wrapping_sub(self.due);
            let passed = late.checked_div(self.every).unwrap_or(0) + 1;
            self.due.wrapping_add(passed.wrapping_mul(self.every))
        };
        Self {
            due,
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
        }
    }

    /// The number of a new operation that a function waits for.
    pub fn new_operation(&mut self) -> u32 {
        // The numbers of the files of the platform are above.
        self.operations = self.operations.wrapping_add(1) & 0x7FFF_FFFF;
        self.operations
    }

    /// Notes a wait. There is room for the program's and for one of a call,
    /// and the runner takes out those that have ended.
    pub(crate) fn wait(&mut self, wait: Wait) {
        if let Some(free) = self.waits.iter_mut().find(|entry| entry.is_none()) {
            *free = Some(wait);
        }
    }

    /// The number that the object gets when the event is taken, if it gets
    /// another one.
    pub(crate) fn next_number(&self) -> Option<NonZeroU64> {
        self.next_number
    }

    /// The program has the event of this kind.
    pub(crate) fn taken(&mut self, kind: u16) {
        self.ticked = kind == TICK;
        if !self.ticked {
            self.pending = None;
        }
        self.next_number = None;
    }

    /// Cancels the waits, for a process that only runs `on_exit` from now on.
    pub(crate) fn drop_waits(&mut self, ipc: &mut Ipc<'_>) {
        for entry in &mut self.waits {
            if let Some(Wait::Next { timer, .. }) = entry.take() {
                cancel(ipc, timer.map(|(timer, _)| timer));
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
        timer: &mut Option<(TimerId, u32)>,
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
        self.next_number = None;
        let ticks = Ticks::of(number);
        let clock = now.0 as u32;
        let mut left = ticks.left(clock);
        if let Some((id, due)) = *timer {
            // A fired timer is never kept, and the tick that it was set for
            // is due: after 24 days the clock takes that as far ahead. One
            // set for another time is stale, as another wait of the object
            // has taken its tick.
            let fired = ipc.timers.take(id) == Ok(true);
            let stale = left.is_none() || due != ticks.due;
            if stale && !fired {
                let _ = ipc.timers.cancel(id);
            }
            if stale || fired {
                *timer = None;
            }
            if fired && !stale {
                left = Some(0);
                // Should a button go first, the object keeps that its tick is
                // due: the timer no longer says so.
                let due = Ticks {
                    fresh: true,
                    ..ticks
                };
                self.next_number = Some(due.number());
            }
        }
        if left == Some(0) && (self.pending.is_none() || !self.ticked) {
            self.next_number = Some(ticks.after(clock).number());
            return Some((TICK, 0));
        }
        if self.pending.is_none()
            && timer.is_none()
            && let Some(left) = left
        {
            let set = ipc.timers.once(process, now, u64::from(left));
            *timer = set.ok().map(|timer| (timer, ticks.due));
        }
        self.pending
    }
}

/// The number of a new object of `zeniba.events` with a tick every `every`
/// ms, 0 for none.
pub(crate) fn new_events(every: u32) -> NonZeroU64 {
    let ticks = Ticks {
        due: 0,
        every,
        fresh: every > 0,
    };
    ticks.number()
}

pub(crate) fn cancel(ipc: &mut Ipc<'_>, timer: Option<TimerId>) {
    if let Some(timer) = timer {
        let _ = ipc.timers.cancel(timer);
    }
}
