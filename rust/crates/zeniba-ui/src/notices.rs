//! The notices that wait, and the one that is up.

use core::sync::atomic::{AtomicBool, AtomicU32, Ordering};

use zeniba_core::Error;
use zeniba_core::input::Micros;
use zeniba_draw::canvas::Canvas;
use zeniba_draw::picture::WIDTH;

/// The content of a notice: 40 rows at the top of the panel.
pub trait Notice {
    /// Draws on rows that are black, in the coordinates of the panel.
    fn paint(&self, canvas: &mut Canvas<'_, WIDTH>);
}

/// Who sends a notice. Each has its own limit.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Source {
    System,
    Background0,
    Background1,
}

/// Notices of the system that can wait. A background process has one.
pub const SYSTEM_WAITING: usize = 3;
const WAITING: usize = SYSTEM_WAITING + 2;
/// A notice that could not be shown for this long is dropped.
pub const WAIT_US: u64 = 60_000_000;
/// How long a notice stays, from when it is on the panel.
pub const SHOW_US: u64 = 5_000_000;
/// A background process is accepted this often. A little under 10 s: the tick
/// of a loop of 10 s comes more or less late, and the one after a late one is
/// closer than that to it.
pub const BACKGROUND_EVERY_US: u64 = 9_900_000;

/// The limits of one background process, for a sender that has to answer the
/// program before the compositor has the notice. A notice that [`Gate::take`]
/// accepts is not refused by [`crate::Compositor::notify`] at the time that it
/// gave, as long as [`Gate::left`] is called when the notice has left the
/// waiting ones.
#[derive(Default)]
pub struct Gate {
    /// When the last was accepted, in milliseconds that wrap.
    last_ms: AtomicU32,
    /// Whether one was accepted at all: every number is a time.
    any: AtomicBool,
    waits: AtomicBool,
}

impl Gate {
    pub const fn new() -> Self {
        Self {
            last_ms: AtomicU32::new(0),
            any: AtomicBool::new(false),
            waits: AtomicBool::new(false),
        }
    }

    /// The time to hand the notice on with, or `None`: one waits, or the last
    /// was accepted too short ago. Only the process of the limits calls this.
    pub fn take(&self, now: Micros) -> Option<Micros> {
        let ms = now.0 / 1_000;
        // A difference that has wrapped can only refuse one too many.
        let short = ms as u32;
        let last = self.last_ms.load(Ordering::Relaxed);
        let soon = u64::from(short.wrapping_sub(last)) < BACKGROUND_EVERY_US / 1_000;
        if self.waits.load(Ordering::Acquire) || (self.any.load(Ordering::Relaxed) && soon) {
            return None;
        }
        self.last_ms.store(short, Ordering::Relaxed);
        self.any.store(true, Ordering::Relaxed);
        self.waits.store(true, Ordering::Release);
        Some(Micros(ms.saturating_mul(1_000)))
    }

    /// The notice waits no more: it is up, dropped or was refused after all.
    pub fn left(&self) {
        self.waits.store(false, Ordering::Release);
    }
}

struct Waiting<N> {
    notice: N,
    source: Source,
    serial: u64,
    deadline: Micros,
}

pub(crate) struct Current<N> {
    pub notice: N,
    pub serial: u64,
    /// The end of its wait, which holds until it is on the panel.
    deadline: Micros,
    until: Option<Micros>,
}

impl<N> Current<N> {
    /// When it is dropped.
    fn end(&self) -> Micros {
        self.until.unwrap_or(self.deadline)
    }
}

pub(crate) struct Notices<N> {
    waiting: [Option<Waiting<N>>; WAITING],
    current: Option<Current<N>>,
    /// When each background process was last accepted.
    accepted: [Option<Micros>; 2],
    serial: u64,
}

fn after(at: Micros, us: u64) -> Micros {
    Micros(at.0.saturating_add(us))
}

impl<N> Notices<N> {
    pub(crate) fn new() -> Self {
        Self {
            waiting: [const { None }; WAITING],
            current: None,
            accepted: [None; 2],
            serial: 0,
        }
    }

    /// `Busy` if the source has as many waiting as it may, or if a background
    /// process asks again too soon.
    pub(crate) fn push(&mut self, source: Source, notice: N, now: Micros) -> Result<(), Error> {
        let limit = match source {
            Source::System => SYSTEM_WAITING,
            Source::Background0 | Source::Background1 => 1,
        };
        let held = self.waiting.iter().flatten();
        if held.filter(|held| held.source == source).count() >= limit {
            return Err(Error::Busy);
        }
        let [first, second] = &mut self.accepted;
        let last = match source {
            Source::System => None,
            Source::Background0 => Some(first),
            Source::Background1 => Some(second),
        };
        if let Some(last) = &last
            && last.is_some_and(|at| now < after(at, BACKGROUND_EVERY_US))
        {
            return Err(Error::Busy);
        }
        let free = self.waiting.iter_mut().find(|held| held.is_none());
        let free = free.ok_or(Error::Busy)?;
        self.serial = self.serial.saturating_add(1);
        *free = Some(Waiting {
            notice,
            source,
            serial: self.serial,
            deadline: after(now, WAIT_US),
        });
        if let Some(last) = last {
            *last = Some(now);
        }
        Ok(())
    }

    /// Whether a notice of `source` waits to go up.
    pub(crate) fn waits(&self, source: Source) -> bool {
        self.waiting
            .iter()
            .flatten()
            .any(|held| held.source == source)
    }

    /// Drops what has had its time. Without a page, the oldest one that waits
    /// goes up if none is.
    pub(crate) fn tick(&mut self, now: Micros, page_up: bool) {
        if self.current.as_ref().is_some_and(|c| c.end() <= now) {
            self.current = None;
        }
        for held in &mut self.waiting {
            if held.as_ref().is_some_and(|held| held.deadline <= now) {
                *held = None;
            }
        }
        if page_up || self.current.is_some() {
            return;
        }
        let oldest = self
            .waiting
            .iter_mut()
            .filter(|held| held.is_some())
            .min_by_key(|held| held.as_ref().map(|held| held.serial));
        self.current = oldest.and_then(Option::take).map(|held| Current {
            notice: held.notice,
            serial: held.serial,
            deadline: held.deadline,
            until: None,
        });
    }

    pub(crate) fn current(&self) -> Option<&Current<N>> {
        self.current.as_ref()
    }

    /// The notice with `serial` is on the panel.
    pub(crate) fn shown(&mut self, serial: u64, now: Micros) {
        if let Some(current) = &mut self.current
            && current.serial == serial
            && current.until.is_none()
        {
            current.until = Some(after(now, SHOW_US));
        }
    }

    /// When [`Notices::tick`] has something to do next.
    pub(crate) fn deadline(&self) -> Option<Micros> {
        let current = self.current.as_ref().map(Current::end);
        let waiting = self.waiting.iter().flatten().map(|held| held.deadline);
        waiting.chain(current).min()
    }
}
