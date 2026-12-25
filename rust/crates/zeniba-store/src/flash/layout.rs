//! The partitions of the 16 MiB flash, `docs/storage.md` "Layout". Offsets
//! count from the start of flash.

use super::Error;

pub const FLASH_BYTES: u32 = 16 * 1024 * 1024;
/// The unit of an erase.
pub const SECTOR: u32 = 4096;
/// The unit of a program.
pub const PAGE: u32 = 256;
/// The block that UF2 files write near the end of flash for RP2350-E10.
pub const E10_BLOCK: u32 = 0xff_ff00;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Part {
    /// Code. Written by UF2 only.
    Firmware,
    /// ROMFS. Written by UF2 only.
    Recovery,
    /// The FAT volume.
    Public,
    /// The littlefs volume.
    Private,
    /// The end of flash, never written.
    Reserved,
}

pub const PARTS: [Part; 5] = [
    Part::Firmware,
    Part::Recovery,
    Part::Public,
    Part::Private,
    Part::Reserved,
];

impl Part {
    pub const fn offset(self) -> u32 {
        match self {
            Part::Firmware => 0,
            Part::Recovery => 0x20_0000,
            Part::Public => 0x30_0000,
            Part::Private => 0xf0_0000,
            Part::Reserved => 0xff_e000,
        }
    }

    /// Length in bytes.
    pub const fn size(self) -> u32 {
        match self {
            Part::Firmware => 0x20_0000,
            Part::Recovery => 0x10_0000,
            Part::Public => 0xc0_0000,
            Part::Private => 0x0f_e000,
            Part::Reserved => 0x2000,
        }
    }

    pub const fn writable(self) -> bool {
        matches!(self, Part::Public | Part::Private)
    }

    /// The flash offset of `len` bytes at `offset` in the partition. `offset`
    /// and `len` must be multiples of `unit`, which is 1 for a read.
    pub const fn locate(self, offset: u32, len: u32, unit: u32) -> Result<u32, Error> {
        if len == 0 || !offset.is_multiple_of(unit) || !len.is_multiple_of(unit) {
            return Err(Error::Invalid);
        }
        if offset >= self.size() || len > self.size() - offset {
            return Err(Error::Range);
        }
        // Inside the flash, so this cannot overflow.
        Ok(self.offset() + offset)
    }

    /// As [`Part::locate`] for a change of the flash.
    pub const fn locate_mut(self, offset: u32, len: u32, unit: u32) -> Result<u32, Error> {
        match self.locate(offset, len, unit) {
            Ok(_) if !self.writable() => Err(Error::ReadOnly),
            other => other,
        }
    }
}

/// The partition of an absolute flash range and the offset inside it. A range
/// that leaves the flash or touches two partitions is refused.
pub fn resolve(at: u32, len: u32) -> Result<(Part, u32), Error> {
    if len == 0 {
        return Err(Error::Invalid);
    }
    for part in PARTS {
        if let Some(offset) = at.checked_sub(part.offset())
            && offset < part.size()
        {
            return part.locate(offset, len, 1).map(|_| (part, offset));
        }
    }
    Err(Error::Range)
}

const _: () = {
    let [firmware, recovery, public, private, reserved] = PARTS;
    assert!(firmware.offset() == 0);
    assert!(firmware.offset() + firmware.size() == recovery.offset());
    assert!(recovery.offset() + recovery.size() == public.offset());
    assert!(public.offset() + public.size() == private.offset());
    assert!(private.offset() + private.size() == reserved.offset());
    assert!(reserved.offset() + reserved.size() == FLASH_BYTES);
    assert!(E10_BLOCK >= reserved.offset() && E10_BLOCK + PAGE <= FLASH_BYTES);
    let mut i = 0;
    let all = [firmware, recovery, public, private, reserved];
    while i < all.len() {
        #[allow(
            clippy::indexing_slicing,
            reason = "i < len, and no iterators in const"
        )]
        let part = all[i];
        assert!(part.offset() % SECTOR == 0 && part.size() % SECTOR == 0 && part.size() > 0);
        i += 1;
    }
    // What V1's volumes need: 3072 sectors of FAT, littlefs of 254 blocks.
    assert!(public.size() / SECTOR == 3072);
    assert!(private.size() / SECTOR == 254);
    assert!(!firmware.writable() && !recovery.writable() && !reserved.writable());
};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_range_resolves_to_one_partition() {
        assert_eq!(resolve(0, 1), Ok((Part::Firmware, 0)));
        assert_eq!(resolve(0x1f_ffff, 1), Ok((Part::Firmware, 0x1f_ffff)));
        assert_eq!(resolve(0x1f_ffff, 2), Err(Error::Range));
        assert_eq!(resolve(0x30_0000, 0xc0_0000), Ok((Part::Public, 0)));
        assert_eq!(resolve(0x30_0000, 0xc0_0001), Err(Error::Range));
        assert_eq!(resolve(FLASH_BYTES, 1), Err(Error::Range));
        assert_eq!(resolve(0xff_f000, u32::MAX), Err(Error::Range));
        assert_eq!(resolve(0x30_0000, 0), Err(Error::Invalid));
        assert_eq!(resolve(E10_BLOCK, 256), Ok((Part::Reserved, 0x1f00)));
    }

    #[test]
    fn limits_are_checked_before_any_use() {
        let private = Part::Private;
        assert_eq!(private.locate_mut(1, SECTOR, SECTOR), Err(Error::Invalid));
        assert_eq!(
            private.locate_mut(0, SECTOR - 1, SECTOR),
            Err(Error::Invalid)
        );
        assert_eq!(private.locate_mut(0, 0, SECTOR), Err(Error::Invalid));
        assert_eq!(
            private.locate_mut(private.size(), SECTOR, SECTOR),
            Err(Error::Range)
        );
        assert_eq!(
            private.locate_mut(private.size() - SECTOR, 2 * SECTOR, SECTOR),
            Err(Error::Range)
        );
        assert_eq!(
            Part::Public.locate_mut(0xffff_f000, 2 * SECTOR, SECTOR),
            Err(Error::Range)
        );
        assert_eq!(
            Part::Firmware.locate_mut(0, SECTOR, SECTOR),
            Err(Error::ReadOnly)
        );
        assert_eq!(
            Part::Recovery.locate_mut(0, SECTOR, SECTOR),
            Err(Error::ReadOnly)
        );
        assert_eq!(
            Part::Reserved.locate_mut(0, SECTOR, SECTOR),
            Err(Error::ReadOnly)
        );
        assert_eq!(private.locate_mut(0, SECTOR, SECTOR), Ok(0xf0_0000));
        assert_eq!(Part::Firmware.locate(0, 16, 1), Ok(0));
    }
}
