//! The checks of a mount, those of docs/volumes.md. They only read.

use core::ops::ControlFlow;

use hadris_fat::FatKind;
use hadris_fat::embedded::MountToken;
use hadris_fs::{DirCursor, ErrorKind};

use super::cache::{BLOCK, Cache, Device, Driver};
use super::{Corrupt, NAMES};
use crate::device::Flash;
use crate::flash::{PAGE, SECTOR};

/// Longest name in UTF-16 units.
const UNITS: usize = 255;
/// Where the four entries of a partition table begin.
const PARTITIONS: usize = 446;
/// FatFs's limits of clusters for FAT12 and FAT16, one above the driver's for
/// FAT12.
const MAX_FAT12: u32 = 0xff5;
const MAX_FAT16: u32 = 0xfff5;
/// Bytes that no FAT implementation puts into a name.
const FORBIDDEN: &[u8] = b"\"*/:<>?\\|";

/// A failed read is told apart by the caller, from the device.
pub(super) fn volume<F: Flash>(
    cache: &mut Cache<'_, F>,
    names: &mut [u32; NAMES],
) -> Result<(), Corrupt> {
    let (start, sector) = find(cache)?;
    cache.set_start(start);
    let mut token = MountToken::new();
    let device: &mut Device<'_> = cache;
    let mut fat: Driver<'_> = Driver::mount(device, &mut token).map_err(|_| Corrupt::NotFat)?;
    // FatFs takes the FAT type from the number of clusters, the driver FAT32
    // from the layout. Where they differ, V1 refuses or reads another volume.
    let clusters = fat.info().max_cluster().saturating_sub(1);
    let fat32 = fat.info().kind() == FatKind::Fat32;
    if !v1_takes(&sector) || fat32 != (clusters > MAX_FAT16) || clusters == MAX_FAT12 {
        return Err(Corrupt::NotFat);
    }
    root(&mut fat, names)?;
    // A lookup of a missing name reads the whole root once more, so that no
    // short listing passes for an empty folder.
    match fat.metadata(fat.root(), "zeniba-lookup") {
        Ok(_) => Ok(()),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(()),
        Err(_) => Err(Corrupt::Root),
    }
}

/// The sector the volume starts at and the first bytes of its boot sector, as
/// FatFs's `find_volume` finds them: sector 0, or else the first of the four
/// entries of a partition table that holds a FAT. The table counts in sectors
/// of 4 KB, as V1's block device does.
fn find<F: Flash>(cache: &mut Cache<'_, F>) -> Result<(u32, [u8; BLOCK]), Corrupt> {
    let (mut erased, mut zero) = (true, true);
    let mut chunk = [0; PAGE as usize];
    for offset in (0..SECTOR).step_by(PAGE as usize) {
        let read = cache.part.read(0, offset, &mut chunk);
        read.map_err(|_| Corrupt::NotFat)?;
        erased &= chunk.iter().all(|&byte| byte == 0xff);
        zero &= chunk.iter().all(|&byte| byte == 0);
    }
    if erased {
        return Err(Corrupt::Erased);
    }
    if zero {
        return Err(Corrupt::Zero);
    }
    let first = first_block(cache, 0)?;
    if !signed(&first) {
        return Err(Corrupt::NotFat);
    }
    if is_fat(&first) {
        return Ok((0, first));
    }
    let table = first.get(PARTITIONS..PARTITIONS + 64).unwrap_or_default();
    for entry in table.as_chunks::<16>().0 {
        let &[_, _, _, _, system, _, _, _, a, b, c, d, ..] = entry;
        let start = u32::from_le_bytes([a, b, c, d]);
        if system == 0 || start == 0 || start >= cache.part.blocks() {
            continue;
        }
        let sector = first_block(cache, start)?;
        if signed(&sector) && is_fat(&sector) {
            return Ok((start, sector));
        }
    }
    Err(Corrupt::NotFat)
}

fn first_block<F: Flash>(cache: &mut Cache<'_, F>, sector: u32) -> Result<[u8; BLOCK], Corrupt> {
    let mut block = [0; BLOCK];
    let read = cache.part.read(sector, 0, &mut block);
    read.map_err(|_| Corrupt::NotFat)?;
    Ok(block)
}

fn signed(sector: &[u8; BLOCK]) -> bool {
    sector.ends_with(&[0x55, 0xaa])
}

/// FatFs's test for a FAT boot sector: a jump and the type as text.
fn is_fat(sector: &[u8; BLOCK]) -> bool {
    matches!(sector.first(), Some(0xe8 | 0xe9 | 0xeb))
        && (sector.get(54..57) == Some(b"FAT") || sector.get(82..87) == Some(b"FAT32"))
}

/// What FatFs asks of the boot sector beyond what the driver does: its sector
/// size and whole sectors of root entries.
fn v1_takes(sector: &[u8; BLOCK]) -> bool {
    let word = |at: usize| {
        let bytes = sector.get(at..at + 2);
        bytes.map(|bytes| {
            bytes
                .iter()
                .rev()
                .fold(0, |word, &b| word << 8 | u32::from(b))
        })
    };
    word(11) == Some(SECTOR) && word(17).is_some_and(|entries| entries % (SECTOR / 32) == 0)
}

fn fold(unit: u16) -> u16 {
    match u8::try_from(unit) {
        Ok(byte) => u16::from(byte.to_ascii_lowercase()),
        Err(_) => unit,
    }
}

/// FNV-1a over the folded name.
fn hash(name: &[u16]) -> u32 {
    name.iter().fold(0x811c_9dc5, |hash, &unit| {
        (hash ^ u32::from(fold(unit))).wrapping_mul(0x0100_0193)
    })
}

/// Lists the root and checks each entry.
fn root(fat: &mut Driver<'_>, names: &mut [u32; NAMES]) -> Result<(), Corrupt> {
    // Entries below this were found different from all before them.
    let mut compared = 0;
    loop {
        let largest = u64::from(crate::flash::Part::Public.size());
        let mut index = 0;
        let mut fault = None;
        let mut alike = None;
        fat.list(fat.root(), DirCursor::START, |entry| {
            let name = entry.name_utf16();
            if name.iter().any(|&unit| {
                unit < 0x20 || u8::try_from(unit).is_ok_and(|byte| FORBIDDEN.contains(&byte))
            }) {
                fault = Some(Corrupt::Name);
                return ControlFlow::Break(());
            }
            if entry.len() > largest {
                fault = Some(Corrupt::TooLarge);
                return ControlFlow::Break(());
            }
            let hash = hash(name);
            if index >= compared {
                let before = names.iter().take(index);
                if let Some(first) = before.into_iter().position(|&other| other == hash) {
                    alike = Some((first, index));
                    return ControlFlow::Break(());
                }
            }
            if let Some(slot) = names.get_mut(index) {
                *slot = hash;
            }
            index += 1;
            ControlFlow::Continue(())
        })
        .map_err(|_| Corrupt::Root)?;
        if let Some(fault) = fault {
            return Err(fault);
        }
        let Some((first, second)) = alike else {
            return Ok(());
        };
        // Equal hashes are nearly always equal names: compare them.
        let mut one = [0; UNITS];
        let mut other = [0; UNITS];
        let one = nth(fat, first, &mut one)?;
        let other = nth(fat, second, &mut other)?;
        if one
            .iter()
            .map(|&unit| fold(unit))
            .eq(other.iter().map(|&unit| fold(unit)))
        {
            return Err(Corrupt::SameName);
        }
        compared = second + 1;
    }
}

/// The name of the root's `index`th entry.
fn nth<'n>(
    fat: &mut Driver<'_>,
    index: usize,
    out: &'n mut [u16; UNITS],
) -> Result<&'n [u16], Corrupt> {
    let mut at = 0;
    let mut len = 0;
    fat.list(fat.root(), DirCursor::START, |entry| {
        if at < index {
            at += 1;
            return ControlFlow::Continue(());
        }
        let name = entry.name_utf16();
        len = name.len().min(UNITS);
        for (to, &from) in out.iter_mut().zip(name) {
            *to = from;
        }
        ControlFlow::Break(())
    })
    .map_err(|_| Corrupt::Root)?;
    out.get(..len).ok_or(Corrupt::Root)
}
