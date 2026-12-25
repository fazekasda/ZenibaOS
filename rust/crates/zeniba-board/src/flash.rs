//! Erase and program of the flash while core 1 runs and PSRAM is in use.
//!
//! What Embassy's routines do at the pinned revision: they pause core 1 (which
//! then waits in SRAM, see [`crate::core1`]), mask interrupts, wait for DMA that
//! reads outside SRAM, clean the XIP cache, call the boot ROM, set XIP up again
//! with the boot ROM's own function and put back the five QMI registers of the
//! PSRAM window. That function leaves the flash read timing at the boot ROM's
//! values, so this module puts back ours.
//!
//! Each call into Embassy covers at most one sector, so that interrupts are off
//! for one sector erase at the longest.
//!
//! The set-up function that Embassy calls is a copy of the boot RAM's code in a
//! buffer on the stack. Stacks are not executable, so core 0's MPU is off for
//! the whole operation, the timing restore included (see [`crate::mpu`]). Core 1
//! waits in SRAM code and keeps its MPU.
//!
//! RS24 adds the rules of docs/storage.md: a deadline for the pause, the DMA
//! admission rule, read-back.

use embassy_rp::Peri;
use embassy_rp::flash::{ERASE_SIZE, Flash as Driver, PAGE_SIZE};
use embassy_rp::mode::Blocking;
use embassy_rp::multicore::{CoreId, current_core, pause_core1, resume_core1};
use embassy_rp::{pac, peripherals::FLASH};
use zeniba_store::flash::{FLASH_BYTES, Part};

use crate::{clock, mpu};

const SECTOR: u32 = ERASE_SIZE as u32;
const PAGE: u32 = PAGE_SIZE as u32;
/// The 520 KB of SRAM.
const SRAM: core::ops::Range<usize> = 0x2000_0000..0x2008_2000;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    /// Not inside the partition, or not on a sector or page boundary.
    Range,
    /// The source is not in SRAM. Flash and PSRAM cannot be read while the
    /// flash is written.
    Source,
    /// Called on core 1.
    Core,
    /// The boot ROM uses the plain read command `0x03`. Its XIP set-up would
    /// leave a flash clock that is too fast for it until ours is back.
    SlowRead,
    /// Embassy's driver refused the operation.
    Driver,
}

/// Whole sectors of the flash that a caller may write.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Partition {
    start: u32,
    len: u32,
}

impl Partition {
    /// `start` counts from the start of the flash. `None` unless the range is
    /// whole sectors inside the two volumes.
    pub const fn new(start: u32, len: u32) -> Option<Self> {
        let Some(end) = start.checked_add(len) else {
            return None;
        };
        if len == 0
            || !start.is_multiple_of(SECTOR)
            || !len.is_multiple_of(SECTOR)
            || start < Part::Public.offset()
            || end > Part::Reserved.offset()
        {
            return None;
        }
        Some(Self { start, len })
    }

    /// The flash offset of `len` bytes at `offset` in the partition, if they
    /// lie inside and both are multiples of `unit`.
    const fn locate(self, offset: u32, len: u32, unit: u32) -> Option<u32> {
        let Some(end) = offset.checked_add(len) else {
            return None;
        };
        if len == 0 || !offset.is_multiple_of(unit) || !len.is_multiple_of(unit) || end > self.len {
            return None;
        }
        // Cannot overflow: the partition ends inside the flash.
        Some(self.start + offset)
    }
}

// The limits, checked by the compiler.
const _: () = {
    // Firmware, recovery, the reserved tail and wrapping ranges.
    assert!(Partition::new(0, SECTOR).is_none());
    assert!(Partition::new(0x1f_f000, 0x20_0000).is_none());
    assert!(Partition::new(0x20_0000, SECTOR).is_none());
    assert!(Partition::new(0xff_d000, 2 * SECTOR).is_none());
    assert!(Partition::new(0xff_f000, 0xffff_f000).is_none());
    let Some(part) = Partition::new(0x30_0000, 2 * SECTOR) else {
        panic!("a sector of the public volume");
    };
    assert!(matches!(
        part.locate(SECTOR, SECTOR, SECTOR),
        Some(0x30_1000)
    ));
    assert!(part.locate(SECTOR, 2 * SECTOR, SECTOR).is_none());
    assert!(part.locate(1, SECTOR, SECTOR).is_none());
    assert!(part.locate(0xffff_f000, 2 * SECTOR, SECTOR).is_none());
};

const SIZE: usize = FLASH_BYTES as usize;

pub struct Flash(Driver<'static, Blocking, SIZE>);

impl Flash {
    pub fn new(flash: Peri<'static, FLASH>) -> Self {
        Self(Driver::new_blocking(flash))
    }

    /// Erases whole sectors. Core 0 only.
    pub fn erase(&mut self, part: Partition, offset: u32, len: u32) -> Result<(), Error> {
        let at = part.locate(offset, len, SECTOR).ok_or(Error::Range)?;
        // One sector in each section with interrupts off, so that the longest
        // one stays far below the watchdog period, see [`crate::watchdog`]. A
        // caller that erases many sectors also has to show its own sign of
        // life or pause its party.
        for sector in (at..at + len).step_by(ERASE_SIZE) {
            self.run(|driver| driver.blocking_erase(sector, sector + SECTOR))?;
        }
        Ok(())
    }

    /// Programs whole erased pages from a buffer in SRAM. Core 0 only.
    pub fn program(&mut self, part: Partition, offset: u32, data: &[u8]) -> Result<(), Error> {
        let len = u32::try_from(data.len()).map_err(|_| Error::Range)?;
        let at = part.locate(offset, len, PAGE).ok_or(Error::Range)?;
        let source = data.as_ptr() as usize;
        let inside = SRAM.contains(&source)
            && source
                .checked_add(data.len())
                .is_some_and(|end| end <= SRAM.end);
        if !inside {
            return Err(Error::Source);
        }
        // As for `erase`: at most one sector's pages in each section.
        for (part, chunk) in (at..).step_by(ERASE_SIZE).zip(data.chunks(ERASE_SIZE)) {
            self.run(|driver| driver.blocking_write(part, chunk))?;
        }
        Ok(())
    }

    fn run(
        &mut self,
        operation: impl FnOnce(
            &mut Driver<'static, Blocking, SIZE>,
        ) -> Result<(), embassy_rp::flash::Error>,
    ) -> Result<(), Error> {
        // Embassy refuses core 1 too, but the pause below would hang there.
        if current_core() != CoreId::Core0 {
            return Err(Error::Core);
        }
        if pac::QMI.mem(0).rcmd().read().prefix() == clock::PLAIN_READ {
            return Err(Error::SlowRead);
        }
        // Embassy runs code from the stack, see above. The MPU is on again when
        // this function returns, however it returns.
        let _mpu_off = mpu::Off::new();
        let timing = pac::QMI.mem(0).timing().read();
        let result = operation(&mut self.0).map_err(|_| Error::Driver);
        // Core 1 must not fetch from flash while the timing changes.
        pause_core1();
        cortex_m::interrupt::free(|_| clock::write_flash_timing(timing));
        resume_core1();
        result
    }
}
