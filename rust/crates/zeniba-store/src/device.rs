//! A blocking block device over one partition of the flash service, for the
//! filesystems, which are not async. `DESIGN.md` says who may call them.

use crate::flash::{Error, PAGE, Part, SECTOR};

#[cfg(any(test, feature = "test-support"))]
pub mod testing;

/// The flash service as a caller sees it that cannot yield. Offsets count from
/// the start of the partition. A change has happened and was read back when its
/// call returns, and no call waits for another caller's change.
pub trait Flash {
    fn read(&mut self, part: Part, offset: u32, out: &mut [u8]) -> Result<(), Error>;
    /// Writes into erased pages.
    fn program(&mut self, part: Part, offset: u32, data: &[u8]) -> Result<(), Error>;
    fn erase(&mut self, part: Part, offset: u32, len: u32) -> Result<(), Error>;
    /// Replaces whole sectors, erasing and programming.
    fn write(&mut self, part: Part, offset: u32, data: &[u8]) -> Result<(), Error>;
    /// The caller is in a long stretch of reads and is not stuck.
    fn beat(&mut self) {}
}

/// Blocks of 4 KB, one sector each, of one partition.
pub struct PartDevice<F> {
    flash: F,
    part: Part,
    last_error: Option<Error>,
    /// Bytes read since the last beat.
    unbeaten: usize,
}

impl<F: Flash> PartDevice<F> {
    pub fn new(flash: F, part: Part) -> Self {
        Self {
            flash,
            part,
            last_error: None,
            unbeaten: 0,
        }
    }

    pub fn blocks(&self) -> u32 {
        self.part.size() / SECTOR
    }

    /// Why the latest failed call failed.
    pub fn last_error(&self) -> Option<Error> {
        self.last_error
    }

    pub fn flash(&mut self) -> &mut F {
        &mut self.flash
    }

    /// The offset in the partition of `len` bytes at `offset` in `block`. A
    /// damaged volume can ask for anything.
    fn locate(&self, block: u32, offset: u32, len: usize) -> Result<u32, Error> {
        let inside = block < self.blocks()
            && offset <= SECTOR
            && u32::try_from(len).is_ok_and(|len| len <= SECTOR - offset);
        // Inside the partition, so this cannot overflow.
        inside.then(|| block * SECTOR + offset).ok_or(Error::Range)
    }

    /// A long walk that only reads must not count as a stall. The time that
    /// 64 KB take, read without the cache, was not measured and is expected to
    /// be far below the 3 s of the watchdog.
    fn count(&mut self, len: usize) {
        self.unbeaten = self.unbeaten.saturating_add(len);
        if self.unbeaten >= 16 * SECTOR as usize {
            self.unbeaten = 0;
            self.flash.beat();
        }
    }

    fn note(&mut self, result: Result<(), Error>) -> Result<(), Error> {
        if let Err(error) = result {
            self.last_error = Some(error);
        }
        result
    }

    pub fn read(&mut self, block: u32, offset: u32, out: &mut [u8]) -> Result<(), Error> {
        let at = self.locate(block, offset, out.len());
        let result = at.and_then(|at| {
            if out.is_empty() {
                Ok(())
            } else {
                self.count(out.len());
                self.flash.read(self.part, at, out)
            }
        });
        self.note(result)
    }

    /// Writes whole pages of an erased part of a block.
    pub fn program(&mut self, block: u32, offset: u32, data: &[u8]) -> Result<(), Error> {
        let at = self.locate(block, offset, data.len()).and_then(|at| {
            let whole = offset.is_multiple_of(PAGE) && data.len().is_multiple_of(PAGE as usize);
            if whole { Ok(at) } else { Err(Error::Invalid) }
        });
        let result = at.and_then(|at| self.flash.program(self.part, at, data));
        self.note(result)
    }

    pub fn erase(&mut self, block: u32) -> Result<(), Error> {
        let at = self.locate(block, 0, SECTOR as usize);
        let result = at.and_then(|at| self.flash.erase(self.part, at, SECTOR));
        self.note(result)
    }

    /// Replaces the whole block.
    pub fn write_sector(&mut self, block: u32, data: &[u8; SECTOR as usize]) -> Result<(), Error> {
        let at = self.locate(block, 0, data.len());
        let result = at.and_then(|at| self.flash.write(self.part, at, data));
        self.note(result)
    }

    /// Why a call since the last `take_error` failed.
    pub fn take_error(&mut self) -> Option<Error> {
        self.last_error.take()
    }

    /// Nothing waits to be written: each call above returns after its own.
    pub fn sync(&mut self) -> Result<(), Error> {
        Ok(())
    }

    /// Whether every byte of the partition reads as erased. A read that fails
    /// does not show it.
    pub fn blank(&mut self) -> Result<bool, Error> {
        let mut chunk = [0; PAGE as usize];
        for block in 0..self.blocks() {
            for offset in (0..SECTOR).step_by(PAGE as usize) {
                self.read(block, offset, &mut chunk)?;
                if chunk.iter().any(|&byte| byte != 0xff) {
                    return Ok(false);
                }
            }
            self.flash.beat();
        }
        Ok(true)
    }
}

impl<F: Flash> zeniba_lfs::Device for PartDevice<F> {
    fn read(
        &mut self,
        block: u32,
        offset: u32,
        out: &mut [u8],
    ) -> Result<(), zeniba_lfs::DeviceError> {
        PartDevice::read(self, block, offset, out).map_err(|_| zeniba_lfs::DeviceError)
    }

    fn program(
        &mut self,
        block: u32,
        offset: u32,
        data: &[u8],
    ) -> Result<(), zeniba_lfs::DeviceError> {
        PartDevice::program(self, block, offset, data).map_err(|_| zeniba_lfs::DeviceError)
    }

    fn erase(&mut self, block: u32) -> Result<(), zeniba_lfs::DeviceError> {
        PartDevice::erase(self, block).map_err(|_| zeniba_lfs::DeviceError)
    }

    fn sync(&mut self) -> Result<(), zeniba_lfs::DeviceError> {
        PartDevice::sync(self).map_err(|_| zeniba_lfs::DeviceError)
    }
}
