//! A simulated NOR flash behind [`Port`], for tests: an erase sets bits, a
//! program only clears them, the power can fail at any byte of a unit, and
//! there is a second core and a set of DMA channels.
//!
//! The caller owns the cells. They stand for a window of the flash that starts
//! at `base`; what lies outside reads as erased and is counted if written.
//!
//! A power cut leaves the bytes before it changed and the rest as they were.
//! With [`Sim::tear`] a cut unit leaves arbitrary bits instead, as NOR flash
//! may.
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
    /// The state of the noise of a torn unit, never 0.
    noise: Option<u32>,
    paused: bool,
    pub peer: Peer,
    pub context_ok: bool,
    pub guarded: bool,
    /// So many of the next units find the DMA rule broken after the pause.
    pub late_hazards: u32,
    /// A cell that keeps bit 0 set.
    pub stuck: Option<u32>,
    /// Units that reached the flash.
    pub ran: u32,
    /// Units that ran while the other core did.
    pub exposed: u32,
    /// Bytes changed outside the window.
    pub outside: u32,
    /// Units that did not start at a multiple of their size.
    pub misaligned: u32,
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
            noise: None,
            paused: false,
            peer: Peer::Absent,
            context_ok: true,
            guarded: true,
            late_hazards: 0,
            stuck: None,
            ran: 0,
            exposed: 0,
            outside: 0,
            misaligned: 0,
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

    /// From now on a unit that the power cut falls into leaves arbitrary bits:
    /// any value in the rest of an erased sector, any mix of old and new bits
    /// in a programmed page. The same seed gives the same bits.
    pub fn tear(&mut self, seed: u32) {
        // Spread, so that small seeds do not start with zero bytes.
        self.noise = Some(seed.wrapping_mul(0x9e37_79b9) | 1);
    }

    /// Whether the other core is stopped.
    pub fn paused(&self) -> bool {
        self.paused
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

    /// Takes the power for one more byte. `false` once it has failed.
    fn powered(&mut self) -> bool {
        match &mut self.power {
            Some(0) => self.off = true,
            Some(left) => *left -= 1,
            None => {}
        }
        !self.off
    }

    /// The next byte of a torn unit, xorshift32. `None` without [`Sim::tear`].
    fn noise(&mut self) -> Option<u8> {
        let state = self.noise.as_mut()?;
        *state ^= *state << 13;
        *state ^= *state >> 17;
        *state ^= *state << 5;
        Some((*state >> 24) as u8)
    }

    /// Changes one byte.
    fn put(&mut self, at: u32, change: impl FnOnce(u8) -> u8) {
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
        if self.late_hazards > 0 {
            self.late_hazards -= 1;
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
                self.misaligned += u32::from(!at.is_multiple_of(SECTOR));
                for offset in 0..SECTOR {
                    let at = at.saturating_add(offset);
                    if self.powered() {
                        self.put(at, |_| 0xff);
                    } else if let Some(bits) = self.noise() {
                        self.put(at, |_| bits);
                    }
                }
                self.advance(u64::from(SECTOR) / 16);
            }
            Unit::Program { at, page } => {
                self.misaligned += u32::from(!at.is_multiple_of(PAGE));
                // The bytes of a page are programmed together, so a cut inside
                // it may leave any of them half done.
                let torn = self.noise.is_some() && self.power.is_some_and(|left| left < PAGE);
                if torn {
                    self.off = true;
                }
                for (offset, &byte) in (0..PAGE).zip(page) {
                    let at = at.saturating_add(offset);
                    if torn {
                        if let Some(kept) = self.noise() {
                            self.put(at, |cell| cell & (byte | kept));
                        }
                    } else if self.powered() {
                        self.put(at, |cell| cell & byte);
                    }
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
