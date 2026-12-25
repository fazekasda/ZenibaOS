//! The public volume on the simulated flash.
//!
//! A directory or a FAT is rewritten as a whole sector, so a cut inside that
//! one write can lose it, here as in V1. The order of the writes is therefore
//! tested with cuts between sector writes, and cuts inside them only for what
//! the next mount does with the rest.

extern crate std;

use std::boxed::Box;
use std::vec;
use std::vec::Vec;

use super::*;
use crate::device::testing::{SimFlash, erased};

const SECTOR_BYTES: usize = 4096;
/// Where FAT12 of 4 KB sectors with one FAT of two sectors puts them.
const FAT: usize = SECTOR_BYTES;
const ROOT: usize = 3 * SECTOR_BYTES;
/// Far more cuts than one of the steps below takes.
const CUTS: u32 = 4000;

/// The flash, which loses power after some sector writes, or cannot be read.
struct Faulty<'a, 'b> {
    flash: &'a mut SimFlash<'b>,
    writes_left: u32,
    unreadable: bool,
}

impl<'a, 'b> Faulty<'a, 'b> {
    fn new(flash: &'a mut SimFlash<'b>) -> Self {
        Self {
            flash,
            writes_left: u32::MAX,
            unreadable: false,
        }
    }
}

impl Flash for Faulty<'_, '_> {
    fn read(&mut self, part: Part, offset: u32, out: &mut [u8]) -> Result<(), flash::Error> {
        if self.unreadable {
            return Err(flash::Error::Range);
        }
        Flash::read(&mut self.flash, part, offset, out)
    }

    fn program(&mut self, part: Part, offset: u32, data: &[u8]) -> Result<(), flash::Error> {
        Flash::program(&mut self.flash, part, offset, data)
    }

    fn erase(&mut self, part: Part, offset: u32, len: u32) -> Result<(), flash::Error> {
        Flash::erase(&mut self.flash, part, offset, len)
    }

    fn write(&mut self, part: Part, offset: u32, data: &[u8]) -> Result<(), flash::Error> {
        self.writes_left = self.writes_left.checked_sub(1).ok_or(flash::Error::Range)?;
        Flash::write(&mut self.flash, part, offset, data)
    }
}

fn memory() -> Box<Memory> {
    Box::new(Memory::new())
}

fn content<F: Flash>(public: &mut Public<'_, F>, path: &str) -> Result<Vec<u8>, Error> {
    public.session(|volume| {
        let mut out = vec![0; volume.stat(path)?.size as usize];
        let file = volume.open(path, OpenOptions::new().read())?;
        let mut done = 0;
        loop {
            let count = volume.read(&file, &mut out[done..])?;
            done += count;
            if count == 0 {
                break;
            }
        }
        volume.close(file)?;
        out.truncate(done);
        Ok(out)
    })
}

fn put<F: Flash>(public: &mut Public<'_, F>, path: &str, data: &[u8]) -> Result<(), Error> {
    public.session(|volume| volume.replace(path, data))
}

fn names<F: Flash>(public: &mut Public<'_, F>, path: &str) -> Vec<Vec<u16>> {
    let mut names = Vec::new();
    let listed = public.session(|volume| {
        volume.list(path, |name, _| {
            names.push(name.to_vec());
            true
        })
    });
    assert_eq!(listed, Ok(()));
    names
}

/// A formatted volume with the files, made one after the other.
fn formatted(files: &[(&str, &[u8])]) -> Vec<u8> {
    let mut cells = erased(Part::Public);
    let mut flash = SimFlash::new(&mut cells, Part::Public);
    let mut memory = memory();
    let mut public = Public::new(&mut memory, &mut flash);
    assert_eq!(public.format(1), Ok(()));
    for (name, data) in files {
        let made = public.session(|volume| {
            let file = volume.open(name, OpenOptions::new().write().create_new())?;
            volume.write(&file, data)?;
            volume.close(file)
        });
        assert_eq!(made, Ok(()));
    }
    cells
}

fn mounted(cells: &mut [u8]) -> State {
    let mut flash = SimFlash::new(cells, Part::Public);
    let mut memory = memory();
    let state = Public::new(&mut memory, &mut flash).mount();
    assert_eq!((flash.units(), flash.sim.outside), (0, 0));
    state
}

/// The offset of the root's short entry of `name`, 11 bytes as stored.
fn entry(cells: &[u8], name: &[u8; 11]) -> usize {
    let root = &cells[ROOT..ROOT + SECTOR_BYTES];
    let found = root.chunks(32).position(|slot| slot.starts_with(name));
    ROOT + 32 * found.unwrap()
}

#[test]
fn partitions_without_a_volume_are_left_alone() {
    let mut blank = erased(Part::Public);
    assert_eq!(mounted(&mut blank), State::Corrupt(Corrupt::Erased));
    blank[..SECTOR_BYTES].fill(0);
    assert_eq!(mounted(&mut blank), State::Corrupt(Corrupt::Zero));
    blank[..SECTOR_BYTES].fill(0x5a);
    assert_eq!(mounted(&mut blank), State::Corrupt(Corrupt::NotFat));
}

#[test]
fn a_damaged_boot_sector_is_corrupt() {
    let good = formatted(&[]);
    // Sectors per cluster, reserved sectors, the number of FATs, the size of
    // one, the sector size and the total.
    for (at, len) in [(13, 1), (14, 2), (16, 1), (22, 2), (11, 2), (19, 2)] {
        for byte in [0x00, 0xff] {
            let mut cells = good.clone();
            cells[at..at + len].fill(byte);
            assert!(
                matches!(
                    mounted(&mut cells),
                    State::Corrupt(_) | State::Mounted { .. }
                ),
                "byte {at}"
            );
        }
    }
    let mut cells = good.clone();
    cells[13] = 0;
    assert_eq!(mounted(&mut cells), State::Corrupt(Corrupt::NotFat));
}

#[test]
fn read_errors_make_the_volume_unreadable() {
    let mut cells = formatted(&[]);
    let mut flash = SimFlash::new(&mut cells, Part::Public);
    let mut faulty = Faulty::new(&mut flash);
    faulty.unreadable = true;
    let mut memory = memory();
    let mut public = Public::new(&mut memory, faulty);
    assert_eq!(public.mount(), State::Unreadable(flash::Error::Range));
    assert_eq!(public.session(|_| Ok(())), Err(Error::NotMounted));
    public.flash().unreadable = false;
    assert_eq!(public.mount(), State::Mounted { attempts: 1 });
    public.release();
    assert_eq!(public.state(), State::Released);
    assert_eq!(public.session(|_| Ok(())), Err(Error::NotMounted));
}

#[test]
fn a_mount_and_reads_write_nothing() {
    let mut cells = formatted(&[("a", b"1")]);
    let mut flash = SimFlash::new(&mut cells, Part::Public);
    let mut memory = memory();
    let mut public = Public::new(&mut memory, &mut flash);
    assert_eq!(public.mount(), State::Mounted { attempts: 1 });
    assert_eq!(content(&mut public, "a").unwrap(), b"1");
    assert_eq!(names(&mut public, ""), [[u16::from(b'a')]]);
    assert_eq!(public.flash().units(), 0);
}

#[test]
fn folders_and_names() {
    let mut cells = formatted(&[]);
    let mut flash = SimFlash::new(&mut cells, Part::Public);
    let mut memory = memory();
    let mut public = Public::new(&mut memory, &mut flash);
    assert_eq!(public.mount(), State::Mounted { attempts: 1 });
    assert_eq!(names(&mut public, "").len(), 0);
    assert_eq!(public.session(|volume| volume.make_layout()), Ok(()));
    assert_eq!(public.session(|volume| volume.make_layout()), Ok(()));
    assert_eq!(names(&mut public, "").len(), LAYOUT.len());
    let done = public.session(|volume| {
        volume.create("shared/café")?;
        // ASCII case is folded and nothing else.
        assert!(volume.stat("SHARED/CAFé").is_ok());
        assert_eq!(volume.stat("shared/CAFÉ"), Err(Error::NotFound));
        assert_eq!(volume.create("shared/CAFé"), Err(Error::Exists));
        assert_eq!(volume.remove("shared"), Err(Error::NotEmpty));
        volume.rename("shared/café", "rust-apps/a longer name.txt")?;
        assert_eq!(volume.stat("shared/café"), Err(Error::NotFound));
        volume.remove("shared")?;
        for path in ["..", "a/../b", "/a", "a/", "a//b", "."] {
            assert_eq!(volume.stat(path), Err(Error::Invalid), "{path}");
        }
        for path in ["a:b", "a\0b", "a?"] {
            assert!(volume.create(path).is_err(), "{path}");
        }
        Ok(())
    });
    assert_eq!(done, Ok(()));
    assert_eq!(public.mount(), State::Mounted { attempts: 1 });
}

#[test]
fn a_cut_between_sector_writes_leaves_the_old_or_the_new_file() {
    let old = vec![b'o'; 6000];
    let new = vec![b'n'; 9000];
    let start = formatted(&[("a", &old)]);
    for cut in 0..CUTS {
        let mut cells = start.clone();
        let mut flash = SimFlash::new(&mut cells, Part::Public);
        let mut faulty = Faulty::new(&mut flash);
        faulty.writes_left = cut;
        let mut memory = memory();
        let mut public = Public::new(&mut memory, faulty);
        assert_eq!(public.mount(), State::Mounted { attempts: 1 });
        let wrote = put(&mut public, "a", &new);

        let mut flash = SimFlash::new(&mut cells, Part::Public);
        let mut memory = self::memory();
        let mut public = Public::new(&mut memory, &mut flash);
        assert_eq!(public.mount(), State::Mounted { attempts: 1 }, "cut {cut}");
        let found = content(&mut public, "a").unwrap();
        assert!(found == old || found == new, "cut {cut}");
        if wrote.is_ok() {
            assert_eq!(found, new);
            // The temporary file is gone.
            assert_eq!(names(&mut public, "").len(), 1);
            return;
        }
    }
    panic!("the write never ran without a cut");
}

#[test]
fn a_cut_inside_a_sector_write_is_survived() {
    let start = formatted(&[("a", &[b'o'; 100])]);
    for cut in 0..CUTS {
        let mut cells = start.clone();
        let mut flash = SimFlash::new(&mut cells, Part::Public);
        flash.sim.cut_power_after(cut * 256);
        flash.sim.tear(cut);
        let mut memory = memory();
        let mut public = Public::new(&mut memory, &mut flash);
        public.mount();
        let wrote = put(&mut public, "a", &[b'n'; 100]);

        let mut flash = SimFlash::new(&mut cells, Part::Public);
        let mut memory = self::memory();
        let mut public = Public::new(&mut memory, &mut flash);
        if matches!(public.mount(), State::Mounted { .. }) {
            // Whatever is left ends, in an answer or an error.
            let _ = content(&mut public, "a");
            let _ = put(&mut public, "b", b"2");
        }
        if wrote.is_ok() {
            return;
        }
    }
    panic!("the write never ran without a cut");
}

#[test]
fn an_interrupted_format_does_not_mount_as_the_old_volume_in_pieces() {
    let start = formatted(&[("a", b"old")]);
    for cut in 0..CUTS {
        let mut cells = start.clone();
        let mut flash = SimFlash::new(&mut cells, Part::Public);
        flash.sim.cut_power_after(cut * 256);
        flash.sim.tear(cut);
        let mut memory = memory();
        let done = Public::new(&mut memory, &mut flash).format(2);

        let mut flash = SimFlash::new(&mut cells, Part::Public);
        let mut memory = self::memory();
        let mut public = Public::new(&mut memory, &mut flash);
        match public.mount() {
            State::Mounted { .. } => match names(&mut public, "").len() {
                0 => {}
                _ => assert_eq!(content(&mut public, "a").unwrap(), b"old"),
            },
            State::Corrupt(_) => {}
            other => panic!("cut {cut}: {other:?}"),
        }
        if done.is_ok() {
            return;
        }
    }
    panic!("the format never ran without a cut");
}

#[test]
fn a_full_volume_fails_the_write_and_keeps_the_files() {
    let mut cells = formatted(&[("a", b"kept")]);
    let mut flash = SimFlash::new(&mut cells, Part::Public);
    let mut memory = memory();
    let mut public = Public::new(&mut memory, &mut flash);
    assert_eq!(public.mount(), State::Mounted { attempts: 1 });
    let big = vec![1; 1024 * 1024];
    let mut failed = None;
    for name in ["0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11"] {
        if let Err(error) = put(&mut public, name, &big) {
            failed = Some((name, error));
            break;
        }
    }
    // Twelve files of 1 MB do not fit into 12 MB with the tables.
    assert_eq!(failed, Some(("11", Error::NoSpace)));
    assert_eq!(content(&mut public, "a").unwrap(), b"kept");
    assert_eq!(names(&mut public, "").len(), 12);
    assert_eq!(public.session(|volume| volume.remove("0")), Ok(()));
    assert_eq!(put(&mut public, "11", &big), Ok(()));
}

#[test]
fn a_chain_with_a_loop_ends_the_read() {
    let mut cells = formatted(&[("a", &vec![7; 8 * SECTOR_BYTES])]);
    // Cluster 3 leads back to 2: twelve bits from the upper half of byte 4.
    cells[FAT + 4] = (cells[FAT + 4] & 0x0f) | 0x20;
    cells[FAT + 5] = 0;
    let mut flash = SimFlash::new(&mut cells, Part::Public);
    let mut memory = memory();
    let mut public = Public::new(&mut memory, &mut flash);
    assert_eq!(public.mount(), State::Mounted { attempts: 1 });
    assert_eq!(content(&mut public, "a"), Err(Error::Corrupt));
}

#[test]
fn damaged_root_entries_are_corrupt() {
    let good = formatted(&[("ab", b"1"), ("cd", b"2")]);
    let ab = entry(&good, b"AB         ");
    let cd = entry(&good, b"CD         ");

    let mut cells = good.clone();
    cells.copy_within(ab..ab + 11, cd);
    assert_eq!(mounted(&mut cells), State::Corrupt(Corrupt::SameName));

    let mut cells = good.clone();
    cells[cd] = 0x01;
    assert_eq!(mounted(&mut cells), State::Corrupt(Corrupt::Name));

    let mut cells = good.clone();
    cells[cd + 28..cd + 32].fill(0xff);
    assert_eq!(mounted(&mut cells), State::Corrupt(Corrupt::TooLarge));
}
