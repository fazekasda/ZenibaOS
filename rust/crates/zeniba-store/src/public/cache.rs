//! The device the FAT driver sees: blocks of 512 bytes over the partition, with
//! one sector of 4 KB held back.
//!
//! A write goes into the held sector, and the sector goes to the flash when a
//! write leaves it or at [`Cache::commit`]. So the flash only ever holds a
//! state the driver passed through, in the order it passed through them, which
//! is all a flush inside a call could add. `flush` therefore does nothing, and
//! a change to two entries of one sector is one erase.

use core::fmt;
use core::sync::atomic::{AtomicU32, Ordering};

use hadris_fat::embedded::sync::Fat;
use hadris_io::{Error, ErrorKind, ErrorType};
use hadris_storage::sync::BlockDevice;
use hadris_storage::{BlockIndex, BlockSize};

use crate::device::{Flash, PartDevice};
use crate::flash::{self, SECTOR};

pub(super) const BLOCK: usize = 512;
const SECTOR_BYTES: usize = SECTOR as usize;
const PER_SECTOR: u64 = (SECTOR_BYTES / BLOCK) as u64;

/// A flash error as the driver carries it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) struct DeviceError(pub flash::Error);

impl fmt::Display for DeviceError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "flash: {:?}", self.0)
    }
}

impl core::error::Error for DeviceError {}

/// The device as the driver takes it: one type for every flash, so that the
/// driver is compiled once and a [`super::Session`] does not name it.
pub(super) type Device<'s> = dyn BlockDevice<Error = DeviceError> + 's;

/// A mounted volume with two files.
pub(super) type Driver<'s> = Fat<'s, &'s mut Device<'s>, 2>;

pub(super) struct Cache<'m, F> {
    pub(super) part: PartDevice<F>,
    sector: &'m mut [u8; SECTOR_BYTES],
    held: Option<u32>,
    dirty: bool,
    /// The sector the volume starts at, after a partition table.
    start: u32,
    /// The first write that failed. Every later one fails with it: the driver
    /// goes on after an error, and what it would write then, to recover, rests
    /// on writes that did not happen.
    failed: Option<flash::Error>,
    /// While set, writes of block 0 are kept in `boot` and not made.
    holding: bool,
    boot: [u8; BLOCK],
    /// The block that the driver read last: how a [`super::Session`] learns
    /// where a file begins, which the driver does not say.
    last: &'m AtomicU32,
    /// The blocks that may still be read before a session is given up.
    budget: u32,
}

impl<'m, F: Flash> Cache<'m, F> {
    pub(super) fn new(
        part: PartDevice<F>,
        sector: &'m mut [u8; SECTOR_BYTES],
        last: &'m AtomicU32,
    ) -> Self {
        Self {
            part,
            sector,
            held: None,
            dirty: false,
            start: 0,
            failed: None,
            holding: false,
            boot: [0; BLOCK],
            last,
            budget: u32::MAX,
        }
    }

    pub(super) fn limit(&mut self, blocks: u32) {
        self.budget = blocks;
    }

    pub(super) fn set_start(&mut self, sector: u32) {
        self.start = sector;
    }

    /// Forgets the held sector, written or not, and a failed write.
    pub(super) fn reset(&mut self) {
        self.held = None;
        self.dirty = false;
        self.holding = false;
        self.failed = None;
        self.budget = u32::MAX;
    }

    /// Writes the held sector if it has changes. After a failure the sector is
    /// forgotten, so that reads show what the flash holds, and the failure stays
    /// until [`Cache::reset`].
    pub(super) fn commit(&mut self) -> Result<(), flash::Error> {
        self.failed.map_or(Ok(()), Err)?;
        let (true, Some(sector)) = (self.dirty, self.held) else {
            return Ok(());
        };
        self.dirty = false;
        let written = self.part.write_sector(sector, self.sector);
        if let Err(error) = written {
            self.failed = Some(error);
            self.held = None;
        }
        written
    }

    /// Writes zeros over the first sector at once.
    pub(super) fn zero_boot_sector(&mut self) -> Result<(), flash::Error> {
        self.reset();
        self.sector.fill(0);
        self.part.write_sector(0, self.sector)
    }

    /// Holds back the writes of block 0 until [`Cache::release_boot`].
    pub(super) fn hold_boot(&mut self) {
        self.boot = [0; BLOCK];
        self.holding = true;
    }

    /// Writes everything else, then the boot block.
    pub(super) fn release_boot(&mut self) -> Result<(), flash::Error> {
        self.holding = false;
        self.commit()?;
        self.hold_sector(0, false)?;
        if let Some(first) = self.sector.first_chunk_mut::<BLOCK>() {
            *first = self.boot;
        }
        self.dirty = true;
        self.commit()
    }

    /// Makes `sector` the held one. `whole` says that all of it is about to be
    /// overwritten.
    fn hold_sector(&mut self, sector: u32, whole: bool) -> Result<(), flash::Error> {
        if self.held == Some(sector) {
            return Ok(());
        }
        self.commit()?;
        self.held = None;
        if !whole {
            self.part.read(sector, 0, self.sector)?;
        }
        self.held = Some(sector);
        Ok(())
    }

    /// Where `block` of the volume is: its sector of the partition and the
    /// byte in it.
    fn place(&self, block: u64) -> Option<(u32, usize)> {
        let sector = u32::try_from(block / PER_SECTOR).ok()?;
        let sector = sector.checked_add(self.start)?;
        let offset = (block % PER_SECTOR) as usize * BLOCK;
        (sector < self.part.blocks()).then_some((sector, offset))
    }

    fn read_one(&mut self, block: u64, out: &mut [u8]) -> Result<(), flash::Error> {
        self.budget = self.budget.checked_sub(1).ok_or(flash::Error::Range)?;
        let (sector, offset) = self.place(block).ok_or(flash::Error::Range)?;
        if self.holding && block == 0 {
            out.copy_from_slice(self.boot.get(..out.len()).ok_or(flash::Error::Range)?);
            return Ok(());
        }
        if self.held == Some(sector) {
            let held = self.sector.get(offset..offset + out.len());
            out.copy_from_slice(held.ok_or(flash::Error::Range)?);
            return Ok(());
        }
        self.part.read(sector, offset as u32, out)
    }

    fn write_one(&mut self, block: u64, data: &[u8], whole: bool) -> Result<(), flash::Error> {
        self.failed.map_or(Ok(()), Err)?;
        let (sector, offset) = self.place(block).ok_or(flash::Error::Range)?;
        if self.holding && block == 0 {
            let boot = self.boot.get_mut(..data.len());
            boot.ok_or(flash::Error::Range)?.copy_from_slice(data);
            return Ok(());
        }
        // Block 0 of a whole sector is not written while it is held back.
        self.hold_sector(sector, whole && !(self.holding && sector == 0))?;
        let held = self.sector.get_mut(offset..offset + data.len());
        held.ok_or(flash::Error::Range)?.copy_from_slice(data);
        self.dirty = true;
        Ok(())
    }
}

fn failed(error: flash::Error) -> Error<DeviceError> {
    Error::device(DeviceError(error), "flash access failed")
}

impl<F: Flash> ErrorType for Cache<'_, F> {
    type Error = DeviceError;
}

impl<F: Flash> BlockDevice for Cache<'_, F> {
    fn block_size(&self) -> BlockSize {
        const SIZE: BlockSize = match BlockSize::new(BLOCK as u32) {
            Some(size) => size,
            // Evaluated by the compiler alone.
            None => panic!("512 is a block size"),
        };
        SIZE
    }

    fn block_count(&self) -> u64 {
        u64::from(self.part.blocks().saturating_sub(self.start)) * PER_SECTOR
    }

    fn writable(&self) -> bool {
        true
    }

    fn read_blocks(&mut self, first: BlockIndex, buf: &mut [u8]) -> Result<(), Error<Self::Error>> {
        if !buf.len().is_multiple_of(BLOCK) {
            return Err(ErrorKind::InvalidInput.into());
        }
        for (i, out) in (0..).zip(buf.chunks_mut(BLOCK)) {
            let block = first.get().checked_add(i);
            let block = block.ok_or(flash::Error::Range).map_err(failed)?;
            self.read_one(block, out).map_err(failed)?;
            // The volume has far fewer blocks.
            self.last.store(block as u32, Ordering::Relaxed);
        }
        Ok(())
    }

    fn write_blocks(&mut self, first: BlockIndex, buf: &[u8]) -> Result<(), Error<Self::Error>> {
        if !buf.len().is_multiple_of(BLOCK) {
            return Err(ErrorKind::InvalidInput.into());
        }
        let blocks = (buf.len() / BLOCK) as u64;
        for (i, data) in (0..).zip(buf.chunks(BLOCK)) {
            let block = first.get().checked_add(i);
            let block = block.ok_or(flash::Error::Range).map_err(failed)?;
            let whole = block.is_multiple_of(PER_SECTOR) && blocks - i >= PER_SECTOR;
            self.write_one(block, data, whole).map_err(failed)?;
        }
        Ok(())
    }
}
