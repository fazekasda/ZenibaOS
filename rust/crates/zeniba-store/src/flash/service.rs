//! The one path that erases and programs the flash.
//!
//! A change is a [`Job`]. Each call of [`Service::step`] runs at most one
//! unit, one sector erase or one page program, so that nothing waits longer
//! than one unit. For each unit the service
//!
//! 1. has the source of the sector in its own buffer, taken while interrupts
//!    are on, so that the source may lie in PSRAM, in flash or in the sector
//!    that is rewritten;
//! 2. asks its clients to stop DMA on the flash and PSRAM, and waits until the
//!    DMA rule holds;
//! 3. pauses the other core and runs the unit with interrupts masked, where the
//!    rule is checked again. If it no longer holds, the service lets go and
//!    tries again until the same deadline;
//! 4. releases the core and the clients.
//!
//! Every range is checked before any hardware access.

use super::dma::{REASONS, Refusal};
use super::{ERRORS, Error, PAGE, Part, SECTOR};

/// Longest wait of one unit for clients and DMA.
pub const QUIESCE_US: u64 = 50_000;
/// Longest wait of one unit for the other core to stop. It runs no code that
/// masks interrupts for long.
pub const PAUSE_US: u64 = 100_000;
pub const CLIENTS: usize = 4;

const SECTOR_BYTES: usize = SECTOR as usize;
const PAGE_BYTES: usize = PAGE as usize;
/// Bytes compared at a time, on the stack.
const COMPARE_BYTES: usize = 256;

/// A driver whose DMA reads or writes the flash or PSRAM.
pub trait Client: Sync {
    /// Stops starting such transfers, and waits for one in flight until
    /// `deadline_us` at the latest. `false` if it cannot. It must not call the
    /// service or take a lock that the caller of the service may hold.
    fn quiesce(&self, deadline_us: u64) -> bool;
    /// Allows the transfers again.
    fn resume(&self);
}

/// What one masked section does.
#[derive(Debug, Clone, Copy)]
pub enum Unit<'a> {
    /// Erases the sector at this flash offset.
    Erase { at: u32 },
    /// Programs one page at this flash offset.
    Program { at: u32, page: &'a [u8; PAGE_BYTES] },
}

/// A unit that ran.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Ran {
    /// The PSRAM window had to be written back.
    pub qmi_repaired: bool,
}

/// The other core did not stop in time.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Timeout;

/// What the service needs from the chip.
pub trait Port {
    /// A clock that only goes forward.
    fn now_us(&self) -> u64;
    /// Whether the caller may change the flash: thread mode on core 0 with
    /// interrupts on, on a port that allows changes at all.
    fn context_ok(&self) -> bool;
    /// The DMA rule of [`super::dma`] on the present registers.
    fn dma_check(&mut self) -> Result<(), Refusal>;
    /// Stops the other core in code that runs from SRAM, with its interrupts
    /// masked. `Ok(false)` if there is none to stop. After [`Timeout`] the
    /// other core runs, or goes on by itself: nothing calls
    /// [`Port::resume_other`].
    fn pause_other(&mut self, deadline_us: u64) -> Result<bool, Timeout>;
    /// Only after [`Port::pause_other`] gave `Ok(true)`.
    fn resume_other(&mut self);
    /// With interrupts masked: checks the DMA rule again and, if it holds,
    /// runs `unit` and restores the flash timing and the PSRAM window before
    /// interrupts are on again. A refusal means that nothing was touched.
    ///
    /// A port also has to
    /// - write dirty cache lines of the PSRAM back before it leaves XIP mode,
    /// - leave no stale XIP cache line over the changed range,
    /// - read the page of a [`Unit::Program`] while neither flash nor PSRAM can
    ///   be read. It is part of the service's buffer, so the [`Service`] has to
    ///   lie in SRAM.
    fn unit(&mut self, unit: Unit<'_>) -> Result<Ran, Refusal>;
    /// Reads the flash at an offset from its start, past any cache. The caller
    /// keeps the range inside the flash.
    fn read(&mut self, at: u32, out: &mut [u8]);
}

/// Counters since start.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Stats {
    /// Jobs accepted after validation.
    pub jobs: u32,
    pub erased_sectors: u32,
    pub programmed_pages: u32,
    /// Units that ran with the other core held.
    pub units: u32,
    /// Longest masked section, from the pause to the release.
    pub stall_max_us: u64,
    pub stall_total_us: u64,
    pub pause_max_us: u64,
    /// Units with no other core to stop.
    pub no_peer: u32,
    /// Units that waited for DMA.
    pub dma_waits: u32,
    pub dma_wait_max_us: u64,
    /// The rule failed with the other core held, and the unit was tried again.
    pub dma_rechecks: u32,
    /// Units given up for DMA, by [`super::dma::Reason`].
    pub dma_refusals: [u32; REASONS],
    /// The channels behind the last of them.
    pub dma_last_channels: u16,
    pub qmi_repairs: u32,
    pub staged_bytes: u32,
    /// Failed calls, by [`Error`].
    pub errors: [u32; ERRORS],
    pub last_error: Option<Error>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Kind {
    Erase,
    Program,
    Write,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Phase {
    /// Nothing of a next sector is staged or touched.
    Next,
    Erase,
    /// The next page of the staged bytes.
    Program(usize),
}

/// One erase, program or write, with what is left of it.
///
/// While a job is between sectors ([`Job::at_boundary`]) another job may run.
/// Inside a sector its bytes lie in the service. If another job stages bytes
/// there, the next step of this one fails with [`Error::Busy`].
#[derive(Debug)]
pub struct Job<'a> {
    kind: Kind,
    at: u32,
    len: u32,
    src: &'a [u8],
    done: u32,
    phase: Phase,
    /// The number of this job's last staging.
    staged: u32,
    touched: bool,
    failed: Option<Error>,
}

impl Job<'_> {
    /// Bytes from the start that are written and read back, in whole sectors
    /// or for a program in whole staged chunks.
    pub fn done(&self) -> u32 {
        self.done
    }

    /// Whether the bytes after [`Job::done`] were erased or partly
    /// programmed. After a failure a caller must write that sector again.
    pub fn touched(&self) -> bool {
        self.touched
    }

    /// Whether the service holds nothing of this job.
    pub fn at_boundary(&self) -> bool {
        self.phase == Phase::Next
    }

    /// The bytes of the chunk that starts at `done`.
    fn chunk(&self) -> usize {
        (self.len - self.done).min(SECTOR) as usize
    }
}

/// What a step left to do.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Progress {
    /// More units of the same sector.
    Unit,
    /// A sector is finished and others follow.
    Sector,
    Done,
}

/// The state of the service. One owner steps one job at a time. It holds a
/// sector, so place it in a static.
pub struct Service<'c> {
    staging: [u8; SECTOR_BYTES],
    /// The number of the last staging. It tells whose bytes `staging` holds.
    staged: u32,
    clients: [Option<&'c dyn Client>; CLIENTS],
    stats: Stats,
}

impl<'c> Service<'c> {
    pub const fn new() -> Self {
        Self {
            staging: [0; SECTOR_BYTES],
            staged: 0,
            clients: [None; CLIENTS],
            stats: Stats {
                jobs: 0,
                erased_sectors: 0,
                programmed_pages: 0,
                units: 0,
                stall_max_us: 0,
                stall_total_us: 0,
                pause_max_us: 0,
                no_peer: 0,
                dma_waits: 0,
                dma_wait_max_us: 0,
                dma_rechecks: 0,
                dma_refusals: [0; REASONS],
                dma_last_channels: 0,
                qmi_repairs: 0,
                staged_bytes: 0,
                errors: [0; ERRORS],
                last_error: None,
            },
        }
    }

    /// Adds a client, before the first job. [`Error::Busy`] if all places are
    /// taken.
    pub fn register(&mut self, client: &'c dyn Client) -> Result<(), Error> {
        match self.clients.iter_mut().find(|place| place.is_none()) {
            Some(place) => {
                *place = Some(client);
                Ok(())
            }
            None => Err(self.fail(Error::Busy)),
        }
    }

    pub fn stats(&self) -> Stats {
        self.stats
    }

    /// Erases whole sectors.
    pub fn erase<'a>(
        &mut self,
        port: &impl Port,
        part: Part,
        offset: u32,
        len: u32,
    ) -> Result<Job<'a>, Error> {
        let at = part.locate_mut(offset, len, SECTOR);
        self.accept(port, Kind::Erase, at, len, &[])
    }

    /// Programs whole pages. The target is erased, or the read-back fails
    /// unless `src` only clears bits.
    pub fn program<'a>(
        &mut self,
        port: &impl Port,
        part: Part,
        offset: u32,
        src: &'a [u8],
    ) -> Result<Job<'a>, Error> {
        let len = u32::try_from(src.len()).map_err(|_| Error::Range);
        let at = len.and_then(|len| part.locate_mut(offset, len, PAGE));
        self.accept(port, Kind::Program, at, len.unwrap_or(0), src)
    }

    /// Replaces whole sectors: erase, then program. Without a journal: power
    /// lost in between leaves the sector erased or partly written.
    pub fn write<'a>(
        &mut self,
        port: &impl Port,
        part: Part,
        offset: u32,
        src: &'a [u8],
    ) -> Result<Job<'a>, Error> {
        let len = u32::try_from(src.len()).map_err(|_| Error::Range);
        let at = len.and_then(|len| part.locate_mut(offset, len, SECTOR));
        self.accept(port, Kind::Write, at, len.unwrap_or(0), src)
    }

    fn accept<'a>(
        &mut self,
        port: &impl Port,
        kind: Kind,
        at: Result<u32, Error>,
        len: u32,
        src: &'a [u8],
    ) -> Result<Job<'a>, Error> {
        let at = at.and_then(|at| {
            if port.context_ok() {
                Ok(at)
            } else {
                Err(Error::Context)
            }
        });
        match at {
            Ok(at) => {
                self.stats.jobs = self.stats.jobs.wrapping_add(1);
                Ok(Job {
                    kind,
                    at,
                    len,
                    src,
                    done: 0,
                    phase: Phase::Next,
                    staged: 0,
                    touched: false,
                    failed: None,
                })
            }
            Err(error) => Err(self.fail(error)),
        }
    }

    fn fail(&mut self, error: Error) -> Error {
        if let Some(count) = self.stats.errors.get_mut(error as usize) {
            *count = count.wrapping_add(1);
        }
        self.stats.last_error = Some(error);
        error
    }

    /// Runs the next unit of `job`, and its read-back where one ends. A job
    /// that failed stays failed. Everything before [`Job::done`] is complete.
    /// A job must be stepped by the service that made it: the staging numbers
    /// of two services mean nothing to each other.
    pub fn step<P: Port>(&mut self, job: &mut Job<'_>, port: &mut P) -> Result<Progress, Error> {
        if let Some(error) = job.failed {
            return Err(error);
        }
        self.advance(job, port).map_err(|error| {
            job.failed = Some(error);
            // The service holds nothing of it any more. `touched` stays.
            job.phase = Phase::Next;
            self.fail(error)
        })
    }

    fn advance<P: Port>(&mut self, job: &mut Job<'_>, port: &mut P) -> Result<Progress, Error> {
        if job.done >= job.len {
            return Ok(Progress::Done);
        }
        if !port.context_ok() {
            return Err(Error::Context);
        }
        // Before any hardware access: the buffer holds another job's sector.
        if job.kind != Kind::Erase && job.phase != Phase::Next && job.staged != self.staged {
            return Err(Error::Busy);
        }
        let n = job.chunk();
        // `done < len` and the range was checked, so these cannot overflow.
        let at = job.at + job.done;
        if job.phase == Phase::Next {
            if job.kind != Kind::Erase {
                // Before the erase: the source may be this very sector.
                let from = job.src.get(job.done as usize..).and_then(|s| s.get(..n));
                let to = self.staging.get_mut(..n);
                let (Some(from), Some(to)) = (from, to) else {
                    return Err(Error::Range);
                };
                to.copy_from_slice(from);
                self.staged = self.staged.wrapping_add(1);
                job.staged = self.staged;
                self.stats.staged_bytes = self.stats.staged_bytes.wrapping_add(n as u32);
            }
            job.phase = if job.kind == Kind::Program {
                Phase::Program(0)
            } else {
                Phase::Erase
            };
        }
        match job.phase {
            Phase::Next => Err(Error::Range),
            Phase::Erase => {
                run_unit(&self.clients, &mut self.stats, port, Unit::Erase { at })?;
                job.touched = true;
                self.stats.erased_sectors = self.stats.erased_sectors.wrapping_add(1);
                verify(port, at, n, None)?;
                if job.kind == Kind::Write {
                    job.phase = Phase::Program(0);
                    Ok(Progress::Unit)
                } else {
                    Ok(finish(job, n))
                }
            }
            Phase::Program(page) => {
                let start = page * PAGE_BYTES;
                let Some(bytes) = self
                    .staging
                    .get(start..)
                    .and_then(|s| s.first_chunk::<PAGE_BYTES>())
                else {
                    return Err(Error::Range);
                };
                let unit = Unit::Program {
                    at: at + start as u32,
                    page: bytes,
                };
                run_unit(&self.clients, &mut self.stats, port, unit)?;
                job.touched = true;
                self.stats.programmed_pages = self.stats.programmed_pages.wrapping_add(1);
                if start + PAGE_BYTES < n {
                    job.phase = Phase::Program(page + 1);
                    return Ok(Progress::Unit);
                }
                verify(port, at, n, self.staging.get(..n))?;
                Ok(finish(job, n))
            }
        }
    }
}

impl Default for Service<'_> {
    fn default() -> Self {
        Self::new()
    }
}

fn finish(job: &mut Job<'_>, n: usize) -> Progress {
    job.done += n as u32;
    job.touched = false;
    job.phase = Phase::Next;
    if job.done >= job.len {
        Progress::Done
    } else {
        Progress::Sector
    }
}

/// Compares the flash with `expected`, or with the erased value.
fn verify(port: &mut impl Port, at: u32, len: usize, expected: Option<&[u8]>) -> Result<(), Error> {
    let mut read = [0; COMPARE_BYTES];
    for start in (0..len).step_by(COMPARE_BYTES) {
        let Some(read) = read.get_mut(..COMPARE_BYTES.min(len - start)) else {
            return Err(Error::Verify);
        };
        port.read(at + start as u32, read);
        let same = match expected {
            Some(expected) => expected.get(start..start + read.len()) == Some(read),
            None => read.iter().all(|&byte| byte == 0xff),
        };
        if !same {
            return Err(Error::Verify);
        }
    }
    Ok(())
}

/// One unit, from the clients' quiesce to their resume.
fn run_unit<P: Port>(
    clients: &[Option<&dyn Client>; CLIENTS],
    stats: &mut Stats,
    port: &mut P,
    unit: Unit<'_>,
) -> Result<(), Error> {
    let deadline = port.now_us().saturating_add(QUIESCE_US);
    let mut quiesced = 0;
    let mut result = Ok(());
    for client in clients.iter().flatten() {
        if !client.quiesce(deadline) {
            result = Err(Error::Client);
            break;
        }
        quiesced += 1;
    }
    if result.is_ok() {
        result = hold_and_run(stats, port, unit, deadline);
    }
    // In reverse order, and only those that stopped. Places fill from the
    // front, so those are the first ones.
    for client in clients.iter().take(quiesced).rev().flatten() {
        client.resume();
    }
    result
}

fn hold_and_run<P: Port>(
    stats: &mut Stats,
    port: &mut P,
    unit: Unit<'_>,
    deadline: u64,
) -> Result<(), Error> {
    loop {
        // With interrupts on, so that display and radio transfers from SRAM go
        // on.
        let began = port.now_us();
        let mut waited = false;
        while let Err(refusal) = port.dma_check() {
            waited = true;
            if port.now_us() >= deadline {
                return Err(give_up(stats, refusal));
            }
            core::hint::spin_loop();
        }
        if waited {
            stats.dma_waits = stats.dma_waits.wrapping_add(1);
            stats.dma_wait_max_us = stats.dma_wait_max_us.max(port.now_us() - began);
        }

        let pause_began = port.now_us();
        let paused = port
            .pause_other(pause_began.saturating_add(PAUSE_US))
            .map_err(|Timeout| Error::Busy)?;
        let held = port.now_us();
        let ran = port.unit(unit);
        if paused {
            port.resume_other();
        }
        let stall = port.now_us() - held;

        if paused {
            stats.pause_max_us = stats.pause_max_us.max(held - pause_began);
        } else {
            stats.no_peer = stats.no_peer.wrapping_add(1);
        }
        match ran {
            Ok(ran) => {
                stats.units = stats.units.wrapping_add(1);
                stats.stall_total_us = stats.stall_total_us.saturating_add(stall);
                stats.stall_max_us = stats.stall_max_us.max(stall);
                if ran.qmi_repaired {
                    stats.qmi_repairs = stats.qmi_repairs.wrapping_add(1);
                }
                return Ok(());
            }
            Err(refusal) => {
                stats.dma_rechecks = stats.dma_rechecks.wrapping_add(1);
                if port.now_us() >= deadline {
                    return Err(give_up(stats, refusal));
                }
            }
        }
    }
}

fn give_up(stats: &mut Stats, refusal: Refusal) -> Error {
    if let Some(count) = stats.dma_refusals.get_mut(refusal.reason as usize) {
        *count = count.wrapping_add(1);
    }
    stats.dma_last_channels = refusal.channels;
    Error::Busy
}
