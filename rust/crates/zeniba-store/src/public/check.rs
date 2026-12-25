//! The checks of a mount, those of docs/volumes.md. They only read.

use core::ops::ControlFlow;

use hadris_fat::embedded::MountToken;
use hadris_fs::{DirCursor, ErrorKind};

use super::cache::{Cache, Device, Driver};
use super::{Corrupt, NAMES};
use crate::device::Flash;
use crate::flash::{PAGE, SECTOR};

/// Longest name in UTF-16 units.
const UNITS: usize = 255;
/// Bytes that no FAT implementation puts into a name.
const FORBIDDEN: &[u8] = b"\"*/:<>?\\|";

/// A failed read is told apart by the caller, from the device.
pub(super) fn volume<F: Flash>(
    cache: &mut Cache<'_, F>,
    names: &mut [u32; NAMES],
) -> Result<(), Corrupt> {
    boot_sector(cache)?;
    let mut token = MountToken::new();
    let device: &mut Device<'_> = cache;
    let mut fat: Driver<'_> = Driver::mount(device, &mut token).map_err(|_| Corrupt::NotFat)?;
    root(&mut fat, names)?;
    // A lookup of a missing name reads the whole root once more, so that no
    // short listing passes for an empty folder.
    match fat.metadata(fat.root(), "zeniba-lookup") {
        Ok(_) => Ok(()),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(()),
        Err(_) => Err(Corrupt::Root),
    }
}

/// Tells an erased and a zeroed boot sector from other data.
fn boot_sector<F: Flash>(cache: &mut Cache<'_, F>) -> Result<(), Corrupt> {
    let (mut erased, mut zero) = (true, true);
    let mut chunk = [0; PAGE as usize];
    for offset in (0..SECTOR).step_by(PAGE as usize) {
        let read = cache.part.read(0, offset, &mut chunk);
        read.map_err(|_| Corrupt::NotFat)?;
        erased &= chunk.iter().all(|&byte| byte == 0xff);
        zero &= chunk.iter().all(|&byte| byte == 0);
    }
    match (erased, zero) {
        (true, _) => Err(Corrupt::Erased),
        (_, true) => Err(Corrupt::Zero),
        _ => Ok(()),
    }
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
