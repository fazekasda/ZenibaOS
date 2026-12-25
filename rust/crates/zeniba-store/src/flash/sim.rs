//! A simulated NOR flash behind [`Port`], for tests: an erase sets bits, a
//! program only clears them, the power can fail at any byte of a unit, and
//! there is a second core and a set of DMA channels.
//!
//! The caller owns the cells. They stand for a window of the flash that starts
//! at `base`; what lies outside reads as erased and is counted if written.
//!
//! Time passes by 1 µs with each look at the clock.

use core::cell::Cell;

use super::dma::{self, CTRL_BUSY, Reason, Refusal, Register};
use super::{PAGE, Port, Ran, SECTOR, Timeout, Unit};

/// The other core.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Peer {
    Absent,
    /// Stops when asked.
    Running,
    /// Never answers.
    Deaf,
}

#[derive(Clone, Copy, Default)]
struct Channel {
    ctrl: u32,
    read: u32,
    write: u32,
    count: u32,
    reload: u32,
    /// The time at which a busy channel is done.
    until: u64,
}

pub struct Sim<'a> {
    cells: &'a mut [u8],
    base: u32,
    now: Cell<u64>,
    channels: [Channel; dma::CHANNELS],
    /// Bytes that can still change before the power fails.
    power: Option<u32>,
    off: bool,
    paused: bool,
    pub peer: Peer,
    pub context_ok: bool,
    pub guarded: bool,
    /// The next unit finds the DMA rule broken after the pause.
    pub late_hazard: bool,
    /// A cell that keeps bit 0 set.
    pub stuck: Option<u32>,
    /// Units that reached the flash.
    pub ran: u32,
    /// Units that ran while the other core did.
    pub exposed: u32,
    /// Bytes changed outside the window.
    pub outside: u32,
}

impl<'a> Sim<'a> {
    /// Cells as they are: fill them with `0xff` for an erased flash.
    pub fn new(cells: &'a mut [u8], base: u32) -> Self {
        Self {
            cells,
            base,
            now: Cell::new(0),
            channels: [Channel::default(); dma::CHANNELS],
            power: None,
            off: false,
            paused: false,
            peer: Peer::Absent,
            context_ok: true,
            guarded: true,
            late_hazard: false,
            stuck: None,
            ran: 0,
            exposed: 0,
            outside: 0,
        }
    }

    pub fn cells(&self) -> &[u8] {
        self.cells
    }

    /// The power fails when `bytes` more bytes have changed. From then on
    /// nothing changes and the DMA rule refuses, so that a job ends.
    pub fn cut_power_after(&mut self, bytes: u32) {
        self.power = Some(bytes);
    }

    /// Sets a channel's `[CTRL, READ_ADDR, WRITE_ADDR, TRANS_COUNT, DBG_TCR]`.
    /// A busy one finishes after `for_us`.
    pub fn dma(
        &mut self,
        number: usize,
        [ctrl, read, write, count, reload]: [u32; 5],
        for_us: u64,
    ) {
        let until = self.now.get().saturating_add(for_us);
        if let Some(channel) = self.channels.get_mut(number) {
            *channel = Channel {
                ctrl,
                read,
                write,
                count,
                reload,
                until,
            };
        }
    }

    fn advance(&self, us: u64) {
        self.now.set(self.now.get().saturating_add(us));
    }

    /// Changes one byte, if there is still power.
    fn change(&mut self, at: u32, change: impl FnOnce(u8) -> u8) {
        match &mut self.power {
            Some(0) => self.off = true,
            Some(left) => *left -= 1,
            None => {}
        }
        if self.off {
            return;
        }
        let stuck = self.stuck == Some(at);
        let cell = at
            .checked_sub(self.base)
            .and_then(|i| self.cells.get_mut(i as usize));
        match cell {
            Some(cell) => *cell = change(*cell) | (*cell & u8::from(stuck)),
            None => self.outside += 1,
        }
    }
}

impl Port for Sim<'_> {
    fn now_us(&self) -> u64 {
        self.advance(1);
        self.now.get()
    }

    fn context_ok(&self) -> bool {
        self.context_ok
    }

    fn dma_check(&mut self) -> Result<(), Refusal> {
        if self.off {
            return Err(Refusal {
                reason: Reason::Busy,
                channels: 0,
            });
        }
        let now = self.now.get();
        for channel in &mut self.channels {
            if now >= channel.until {
                channel.ctrl &= !CTRL_BUSY;
            }
        }
        dma::check(self.guarded, |number, register| {
            let channel = self.channels.get(number).copied().unwrap_or_default();
            match register {
                Register::Ctrl => channel.ctrl,
                Register::ReadAddr => channel.read,
                Register::WriteAddr => channel.write,
                Register::TransCount => channel.count,
                Register::Reload => channel.reload,
            }
        })
    }

    fn pause_other(&mut self, deadline_us: u64) -> Result<bool, Timeout> {
        match self.peer {
            Peer::Absent => Ok(false),
            Peer::Running => {
                self.paused = true;
                Ok(true)
            }
            Peer::Deaf => {
                self.advance(deadline_us.saturating_sub(self.now.get()));
                Err(Timeout)
            }
        }
    }

    fn resume_other(&mut self) {
        self.paused = false;
    }

    fn unit(&mut self, unit: Unit<'_>) -> Result<Ran, Refusal> {
        if core::mem::take(&mut self.late_hazard) {
            return Err(Refusal {
                reason: Reason::Busy,
                channels: 1 << 15,
            });
        }
        self.dma_check()?;
        if self.peer != Peer::Absent && !self.paused {
            self.exposed += 1;
        }
        self.ran += 1;
        match unit {
            Unit::Erase { at } => {
                for offset in 0..SECTOR {
                    self.change(at.saturating_add(offset), |_| 0xff);
                }
                self.advance(u64::from(SECTOR) / 16);
            }
            Unit::Program { at, page } => {
                for (offset, &byte) in (0..PAGE).zip(page) {
                    self.change(at.saturating_add(offset), |cell| cell & byte);
                }
                self.advance(u64::from(PAGE) / 16);
            }
        }
        Ok(Ran {
            qmi_repaired: false,
        })
    }

    fn read(&mut self, at: u32, out: &mut [u8]) {
        for (at, byte) in (at..).zip(out) {
            let cell = at
                .checked_sub(self.base)
                .and_then(|i| self.cells.get(i as usize));
            *byte = cell.copied().unwrap_or(0xff);
        }
    }
}
