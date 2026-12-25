//! The private volume on the simulated flash. Cuts fall at every 256 bytes,
//! which is every program unit and 16 places in every erase.

extern crate std;

use std::boxed::Box;
use std::vec;
use std::vec::Vec;

use super::*;
use crate::device::testing::{SimFlash, erased};

const BLOCK: usize = 4096;
/// Far more cuts than one of the steps below takes.
const CUTS: u32 = 4000;

fn memory() -> Box<Memory> {
    Box::new(Memory::new())
}

fn content(private: &mut Private<'_, &mut SimFlash<'_>>, path: &str) -> Result<Vec<u8>, Error> {
    let size = private.stat(path)?.size;
    let mut out = vec![0; size as usize];
    let read = private.read(path, 0, &mut out)?;
    out.truncate(read);
    Ok(out)
}

/// A formatted volume with `/rust/a` holding `old`.
fn with_file(old: &[u8]) -> Vec<u8> {
    let mut cells = erased(Part::Private);
    let mut flash = SimFlash::new(&mut cells, Part::Private);
    let mut memory = memory();
    let mut private = Private::open(&mut memory, &mut flash);
    assert_eq!(private.state(), State::Formatted);
    assert_eq!(private.write("a", old), Ok(()));
    cells
}

#[test]
fn a_blank_partition_is_formatted_once() {
    let mut cells = erased(Part::Private);
    let mut flash = SimFlash::new(&mut cells, Part::Private);
    let mut memory = memory();
    assert_eq!(
        Private::open(&mut memory, &mut flash).state(),
        State::Formatted
    );
    let units = flash.units();
    let mut memory = self::memory();
    assert_eq!(
        Private::open(&mut memory, &mut flash).state(),
        State::Mounted
    );
    assert_eq!(flash.units(), units);
    assert_eq!(flash.sim.outside, 0);
}

#[test]
fn other_data_is_left_alone() {
    // One byte that is not erased, at the very end.
    for (at, byte) in [(0, 0x00), (254 * BLOCK - 1, 0x7f)] {
        let mut cells = erased(Part::Private);
        cells[at] = byte;
        let before = cells.clone();
        let mut flash = SimFlash::new(&mut cells, Part::Private);
        let mut memory = memory();
        let mut private = Private::open(&mut memory, &mut flash);
        assert!(matches!(
            private.state(),
            State::Unmounted(Failure::Volume(_))
        ));
        assert_eq!(private.write("a", b"x"), Err(Error::NotMounted));
        assert_eq!(private.stat(""), Err(Error::NotMounted));
        assert_eq!(flash.units(), 0);
        assert_eq!(cells, before);
    }
}

#[test]
fn a_damaged_superblock_leaves_the_volume_alone() {
    let mut cells = with_file(b"old");
    cells[..2 * BLOCK].fill(0);
    let before = cells.clone();
    let mut flash = SimFlash::new(&mut cells, Part::Private);
    let mut memory = memory();
    let private = Private::open(&mut memory, &mut flash);
    assert!(matches!(
        private.state(),
        State::Unmounted(Failure::Volume(_))
    ));
    assert_eq!(flash.units(), 0);
    assert_eq!(cells, before);
}

#[test]
fn a_cut_during_the_first_format_never_leads_to_a_second_one() {
    for cut in 0..CUTS {
        let mut cells = erased(Part::Private);
        let mut flash = SimFlash::new(&mut cells, Part::Private);
        flash.sim.cut_power_after(cut * 256);
        flash.sim.tear(cut);
        let mut memory = memory();
        let first = Private::open(&mut memory, &mut flash).state();

        let mut after = cells.clone();
        let blank = after.iter().all(|&byte| byte == 0xff);
        let mut flash = SimFlash::new(&mut after, Part::Private);
        let mut memory = self::memory();
        let second = Private::open(&mut memory, &mut flash).state();
        match second {
            State::Formatted => assert!(blank),
            State::Mounted => assert!(!blank),
            State::Unmounted(_) => {
                assert!(!blank);
                assert_eq!(flash.units(), 0);
            }
        }
        if first == State::Formatted {
            return;
        }
    }
    panic!("the format never ran without a cut");
}

#[test]
fn a_cut_during_a_write_leaves_the_old_or_the_new_file() {
    // Inline in the folder, and in blocks of its own.
    for (old, new) in [(3, 5), (6000, 9000)] {
        let old = vec![b'o'; old];
        let new = vec![b'n'; new];
        let start = with_file(&old);
        let mut done = false;
        for cut in 0..CUTS {
            let mut cells = start.clone();
            let mut flash = SimFlash::new(&mut cells, Part::Private);
            flash.sim.cut_power_after(cut * 256);
            flash.sim.tear(cut);
            let mut memory = memory();
            let mut private = Private::open(&mut memory, &mut flash);
            let wrote = private.write("a", &new);

            let mut flash = SimFlash::new(&mut cells, Part::Private);
            let mut memory = self::memory();
            let mut private = Private::open(&mut memory, &mut flash);
            assert_eq!(private.state(), State::Mounted);
            let found = content(&mut private, "a").unwrap();
            assert!(found == old || found == new, "cut {cut}");
            if wrote.is_ok() {
                assert_eq!(found, new);
                done = true;
                break;
            }
        }
        assert!(done);
    }
}

#[test]
fn a_full_volume_fails_the_write_and_keeps_the_files() {
    let mut cells = with_file(b"kept");
    let mut flash = SimFlash::new(&mut cells, Part::Private);
    let mut memory = memory();
    let mut private = Private::open(&mut memory, &mut flash);
    let big = vec![1; 64 * BLOCK];
    let mut failed = None;
    for name in ["b", "c", "d", "e", "f", "g"] {
        if let Err(error) = private.write(name, &big) {
            failed = Some((name, error));
            break;
        }
    }
    // Four files of 64 blocks do not fit into 254.
    let (name, error) = failed.unwrap();
    assert_eq!((name, error), ("e", Error::NoSpace));
    assert_eq!(content(&mut private, "a").unwrap(), b"kept");
    assert_eq!(private.remove("b"), Ok(()));
    assert_eq!(private.write("e", &big), Ok(()));
}

#[test]
fn folders_and_names() {
    let mut cells = erased(Part::Private);
    let mut flash = SimFlash::new(&mut cells, Part::Private);
    let mut memory = memory();
    let mut private = Private::open(&mut memory, &mut flash);
    // Nothing is made at the mount.
    assert_eq!(private.stat(""), Err(Error::NotFound));
    assert_eq!(private.make_directory("data"), Ok(()));
    assert_eq!(private.write("data/x", b"1"), Ok(()));
    assert_eq!(private.rename("data/x", "data/y"), Ok(()));
    let mut names = Vec::new();
    let listed = private.list("data", |name, entry| {
        names.push((name.to_vec(), entry.directory, entry.size));
        true
    });
    assert_eq!(listed, Ok(()));
    assert_eq!(names, [(b"y".to_vec(), false, 1)]);
    assert_eq!(private.remove("data"), Err(Error::NotEmpty));
    for to in ["data/b", "data/y/b"] {
        assert_eq!(private.rename("data", to), Err(Error::Invalid), "{to}");
    }
    assert_eq!(content(&mut private, "data/y").unwrap(), b"1");
    for path in ["..", "a/../b", "/a", "a/", "a//b", "a\0b", "."] {
        assert_eq!(private.write(path, b""), Err(Error::Invalid), "{path:?}");
    }
    assert_eq!(private.remove(""), Err(Error::Invalid));
    let long = std::string::String::from_utf8(vec![b'n'; 256]).unwrap();
    assert_eq!(private.stat(&long), Err(Error::NameTooLong));
}
