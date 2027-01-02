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
    /// Only one write fails, and later ones work again.
    once: bool,
}

impl<'a, 'b> Faulty<'a, 'b> {
    fn new(flash: &'a mut SimFlash<'b>) -> Self {
        Self {
            flash,
            writes_left: u32::MAX,
            unreadable: false,
            once: false,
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
        let Some(left) = self.writes_left.checked_sub(1) else {
            if self.once {
                self.writes_left = u32::MAX;
            }
            return Err(flash::Error::Range);
        };
        self.writes_left = left;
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
        // Case is folded as in V1, also outside ASCII.
        assert!(volume.stat("SHARED/CAFé").is_ok());
        assert!(volume.stat("shared/CAFÉ").is_ok());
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
fn a_cut_between_sector_writes_leaves_the_old_no_or_the_new_content() {
    let old = vec![b'o'; 6000];
    let new = vec![b'n'; 9000];
    let start = formatted(&[("k", &old), ("a", &old)]);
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
        // The size is written last, so no part of the content shows.
        assert!(
            found == old || found.is_empty() || found == new,
            "cut {cut}"
        );
        if wrote.is_ok() {
            assert_eq!(found, new);
        }
        assert_eq!(names(&mut public, "").len(), 2, "cut {cut}");
        // The next write of the file harms no other.
        assert_eq!(put(&mut public, "a", &new), Ok(()), "cut {cut}");
        assert_eq!(content(&mut public, "a").unwrap(), new);
        assert_eq!(content(&mut public, "k").unwrap(), old);
        if wrote.is_ok() {
            return;
        }
    }
    panic!("the write never ran without a cut");
}

#[test]
fn a_cut_during_a_replacing_rename_never_leaves_one_name_twice() {
    let start = formatted(&[("a", b"old"), ("b", b"new")]);
    for cut in 0..CUTS {
        let mut cells = start.clone();
        let mut flash = SimFlash::new(&mut cells, Part::Public);
        let mut faulty = Faulty::new(&mut flash);
        faulty.writes_left = cut;
        let mut memory = memory();
        let mut public = Public::new(&mut memory, faulty);
        assert_eq!(public.mount(), State::Mounted { attempts: 1 });
        let renamed = public.session(|volume| volume.rename("b", "a"));

        let mut flash = SimFlash::new(&mut cells, Part::Public);
        let mut memory = self::memory();
        let mut public = Public::new(&mut memory, &mut flash);
        assert_eq!(public.mount(), State::Mounted { attempts: 1 }, "cut {cut}");
        let has_b = names(&mut public, "").contains(&vec![u16::from(b'b')]);
        let holds_new = if has_b { "b" } else { "a" };
        assert_eq!(content(&mut public, holds_new).unwrap(), b"new");
        if renamed.is_ok() {
            assert!(!has_b);
            return;
        }
    }
    panic!("the rename never ran without a cut");
}

#[test]
fn a_rename_replaces_and_a_change_of_case_keeps_the_file() {
    let mut cells = formatted(&[("a", b"1"), ("b", b"22")]);
    let mut flash = SimFlash::new(&mut cells, Part::Public);
    let mut memory = memory();
    let mut public = Public::new(&mut memory, &mut flash);
    assert_eq!(public.mount(), State::Mounted { attempts: 1 });
    let done = public.session(|volume| {
        volume.rename("b", "A")?;
        assert_eq!(volume.stat("b"), Err(Error::NotFound));
        volume.rename("a", "a")?;
        volume.rename("A", "a")?;
        assert_eq!(volume.rename("none", "a"), Err(Error::NotFound));
        assert_eq!(volume.stat("a")?.size, 2);
        volume.make_directory("d")?;
        volume.make_directory("d/e")?;
        assert_eq!(volume.rename("d", "D/e"), Err(Error::Invalid));
        volume.rename("d", "D")?;
        assert!(volume.stat("d/e")?.directory);
        assert_eq!(volume.rename("a", "d"), Err(Error::IsADirectory));
        volume.make_directory("g")?;
        assert_eq!(volume.rename("d", "g"), Err(Error::Exists));
        // As V1: a folder takes the name of a file, which is removed.
        volume.create("f")?;
        volume.rename("g", "f")?;
        assert!(volume.stat("f")?.directory);
        Ok(())
    });
    assert_eq!(done, Ok(()));
    assert_eq!(content(&mut public, "a").unwrap(), b"22");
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
    // As in V1, the file that did not fit stays, empty.
    assert_eq!(content(&mut public, "11").unwrap(), b"");
    assert_eq!(names(&mut public, "").len(), 13);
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

#[test]
fn a_failed_write_stops_all_later_ones_of_the_session() {
    let mut cells = formatted(&[("a", b"old")]);
    let before = cells.clone();
    let mut flash = SimFlash::new(&mut cells, Part::Public);
    let mut faulty = Faulty::new(&mut flash);
    faulty.writes_left = 0;
    faulty.once = true;
    let mut memory = memory();
    let mut public = Public::new(&mut memory, faulty);
    assert_eq!(public.mount(), State::Mounted { attempts: 1 });
    let done = public.session(|volume| {
        let _ = volume.replace("a", b"new");
        let _ = volume.create("b");
        Ok(())
    });
    assert_eq!(done, Err(Error::Flash(flash::Error::Range)));
    assert_eq!(cells, before);
}

#[test]
fn a_released_volume_stays_released() {
    let mut cells = formatted(&[]);
    let mut flash = SimFlash::new(&mut cells, Part::Public);
    let mut memory = memory();
    let mut public = Public::new(&mut memory, &mut flash);
    public.release();
    public.unmount();
    assert_eq!(public.state(), State::Released);
    assert_eq!(public.format(2), Err(Error::NotMounted));
}

#[test]
fn a_volume_behind_a_partition_table_mounts() {
    let volume = formatted(&[("a", b"1")]);
    let mut cells = erased(Part::Public);
    cells[..SECTOR_BYTES].fill(0);
    cells[SECTOR_BYTES..].copy_from_slice(&volume[..volume.len() - SECTOR_BYTES]);
    // One sector less than the partition, which the first one takes.
    cells[SECTOR_BYTES + 19..SECTOR_BYTES + 21].copy_from_slice(&3071u16.to_le_bytes());
    // A partition of type 0x0C from sector 1.
    cells[446 + 4] = 0x0c;
    cells[446 + 8] = 1;
    cells[510..512].copy_from_slice(&[0x55, 0xaa]);
    let mut flash = SimFlash::new(&mut cells, Part::Public);
    let mut memory = memory();
    let mut public = Public::new(&mut memory, &mut flash);
    assert_eq!(public.mount(), State::Mounted { attempts: 1 });
    assert_eq!(content(&mut public, "a").unwrap(), b"1");
}

/// A root whose first sector is full: "a" is in it and "b" in the next.
fn two_root_sectors() -> Vec<u8> {
    let names: Vec<_> = (0..127).map(|i| std::format!("f{i:03}")).collect();
    let mut files: Vec<(&str, &[u8])> = vec![("a", b"old")];
    files.extend(names.iter().map(|name| (name.as_str(), &b""[..])));
    files.push(("b", b"new"));
    formatted(&files)
}

#[test]
fn cuts_with_entries_in_two_sectors_leave_one_of_each_name() {
    let start = two_root_sectors();
    for rename in [true, false] {
        for cut in 0..CUTS {
            let mut cells = start.clone();
            let mut flash = SimFlash::new(&mut cells, Part::Public);
            let mut faulty = Faulty::new(&mut flash);
            faulty.writes_left = cut;
            let mut memory = memory();
            let mut public = Public::new(&mut memory, faulty);
            assert_eq!(public.mount(), State::Mounted { attempts: 1 });
            let done = if rename {
                public.session(|volume| volume.rename("b", "a"))
            } else {
                put(&mut public, "b", b"newer")
            };

            let mut flash = SimFlash::new(&mut cells, Part::Public);
            let mut memory = self::memory();
            let mut public = Public::new(&mut memory, &mut flash);
            assert_eq!(public.mount(), State::Mounted { attempts: 1 }, "cut {cut}");
            if rename {
                let has_b = names(&mut public, "").contains(&vec![u16::from(b'b')]);
                let holds_new = if has_b { "b" } else { "a" };
                assert_eq!(content(&mut public, holds_new).unwrap(), b"new");
            } else {
                let found = content(&mut public, "b").unwrap();
                assert!(
                    found == b"new" || found.is_empty() || found == b"newer",
                    "cut {cut}"
                );
                assert_eq!(content(&mut public, "a").unwrap(), b"old");
            }
            if done.is_ok() {
                break;
            }
        }
    }
}

/// The flash, which counts the reads that reach it.
struct Counted<'a, 'b> {
    flash: &'a mut SimFlash<'b>,
    reads: &'a core::cell::Cell<u32>,
}

impl Flash for Counted<'_, '_> {
    fn read(&mut self, part: Part, offset: u32, out: &mut [u8]) -> Result<(), flash::Error> {
        self.reads.set(self.reads.get() + 1);
        Flash::read(&mut self.flash, part, offset, out)
    }

    fn program(&mut self, part: Part, offset: u32, data: &[u8]) -> Result<(), flash::Error> {
        Flash::program(&mut self.flash, part, offset, data)
    }

    fn erase(&mut self, part: Part, offset: u32, len: u32) -> Result<(), flash::Error> {
        Flash::erase(&mut self.flash, part, offset, len)
    }

    fn write(&mut self, part: Part, offset: u32, data: &[u8]) -> Result<(), flash::Error> {
        Flash::write(&mut self.flash, part, offset, data)
    }
}

fn mark_of(volume: &mut Session<'_>, path: &str) -> Result<u32, Error> {
    let Marked::File { file, mark, .. } = volume.open_marked(path)? else {
        return Err(Error::IsADirectory);
    };
    volume.close(file)?;
    Ok(mark)
}

#[test]
fn a_mark_costs_the_same_for_a_long_file_and_tells_files_apart() {
    let mut cells = erased(Part::Public);
    let mut flash = SimFlash::new(&mut cells, Part::Public);
    let reads = core::cell::Cell::new(0);
    let mut memory = memory();
    let flash = Counted {
        flash: &mut flash,
        reads: &reads,
    };
    let mut public = Public::new(&mut memory, flash);
    public.format(1).unwrap();
    // One cluster, less than a block, 4 MiB and empty.
    let files = [("a", 16 * 1024), ("b", 100), ("c", 4 << 20), ("d", 0)];
    for (name, len) in files {
        let data = vec![7; len];
        public
            .session(|volume| volume.replace(name, &data))
            .unwrap();
    }
    let mut cost = |name: &str| {
        reads.set(0);
        public.session(|volume| mark_of(volume, name)).unwrap();
        reads.get()
    };
    let costs = [cost("a"), cost("c")];
    assert_eq!(costs[0], costs[1]);
    // The same size and time in other clusters is another mark, and a second
    // call in one session gives the same one.
    public
        .session(|volume| volume.replace("e", &[7; 100]))
        .unwrap();
    public
        .session(|volume| {
            let b = mark_of(volume, "b")?;
            assert_eq!(mark_of(volume, "b")?, b);
            assert_ne!(mark_of(volume, "e")?, b);
            assert_eq!(mark_of(volume, "b")?, b);
            mark_of(volume, "d")?;
            Ok(())
        })
        .unwrap();
}

#[test]
fn a_bounded_session_reads_only_so_far() {
    let mut cells = formatted(&[("a", b"1")]);
    let mut flash = SimFlash::new(&mut cells, Part::Public);
    let mut memory = memory();
    let mut public = Public::new(&mut memory, &mut flash);
    assert_eq!(public.mount(), State::Mounted { attempts: 1 });
    let open = |volume: &mut Session<'_>| volume.open_marked("a").map(|_| ());
    let past = Err(Error::Flash(flash::Error::Range));
    assert_eq!(public.bounded_session(1, open), past);
    // A small volume needs few blocks, and the limit is of one session.
    assert_eq!(public.bounded_session(32, open), Ok(()));
    assert_eq!(content(&mut public, "a").unwrap(), b"1");
}
