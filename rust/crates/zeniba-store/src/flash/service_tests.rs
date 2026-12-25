//! The cases of V1's `host_flash.c` that still apply, on the simulated flash.
//! Left out, and why: `DESIGN.md`.

extern crate std;

use std::sync::Mutex;
use std::{string::String, vec, vec::Vec};

use super::dma::{self, Reason};
use super::sim::{Peer, Sim};
use super::*;

const SECTOR_BYTES: usize = SECTOR as usize;
const BASE: u32 = 0xf0_0000;
const SRAM: u32 = 0x2000_0000;
const PIO: u32 = 0x5030_0010;
const FLASH: u32 = 0x1000_0000;
const CTRL: u32 = dma::CTRL_EN | dma::CTRL_BUSY;

fn pattern(sectors: usize, seed: u32) -> Vec<u8> {
    (0..(sectors * SECTOR_BYTES) as u32)
        .map(|i| (i.wrapping_add(seed).wrapping_mul(2_654_435_761) >> 24) as u8)
        .collect()
}

fn erased(cells: &[u8]) -> bool {
    cells.iter().all(|&byte| byte == 0xff)
}

fn sector(cells: &[u8], number: usize) -> &[u8] {
    &cells[number * SECTOR_BYTES..(number + 1) * SECTOR_BYTES]
}

fn run(service: &mut Service<'_>, mut job: Job<'_>, sim: &mut Sim<'_>) -> Result<(), Error> {
    while service.step(&mut job, sim)? != Progress::Done {}
    Ok(())
}

fn write(
    service: &mut Service<'_>,
    sim: &mut Sim<'_>,
    offset: u32,
    src: &[u8],
) -> Result<(), Error> {
    let job = service.write(sim, Part::Private, offset, src)?;
    run(service, job, sim)
}

#[test]
fn write_erase_and_program_change_only_what_they_name() {
    let mut cells = vec![0xff; 6 * SECTOR_BYTES];
    let mut sim = Sim::new(&mut cells, BASE);
    let mut service = Service::new();
    let data = pattern(3, 7);
    assert_eq!(write(&mut service, &mut sim, SECTOR, &data), Ok(()));
    assert!(erased(sector(sim.cells(), 0)) && erased(sector(sim.cells(), 4)));
    assert_eq!(&sim.cells()[SECTOR_BYTES..4 * SECTOR_BYTES], &data[..]);

    // A sector rewritten from a changed copy of itself.
    let mut copy = sector(sim.cells(), 1).to_vec();
    copy[17] ^= 0x5a;
    assert_eq!(write(&mut service, &mut sim, SECTOR, &copy), Ok(()));
    assert_eq!(sector(sim.cells(), 1), &copy[..]);

    let job = service
        .erase(&sim, Part::Private, SECTOR, 2 * SECTOR)
        .unwrap();
    assert_eq!(run(&mut service, job, &mut sim), Ok(()));
    assert!(erased(&sim.cells()[SECTOR_BYTES..3 * SECTOR_BYTES]));
    assert_eq!(sector(sim.cells(), 3), &data[2 * SECTOR_BYTES..]);

    // Pages of an erased sector, as littlefs does.
    let job = service.program(&sim, Part::Private, SECTOR + 512, &data[..768]);
    assert_eq!(run(&mut service, job.unwrap(), &mut sim), Ok(()));
    assert_eq!(
        &sim.cells()[SECTOR_BYTES + 512..SECTOR_BYTES + 1280],
        &data[..768]
    );
    assert!(erased(&sim.cells()[SECTOR_BYTES..SECTOR_BYTES + 512]));
    // A program cannot set bits, and the read-back says so.
    let job = service.program(&sim, Part::Private, SECTOR + 512, &data[1..257]);
    assert_eq!(
        run(&mut service, job.unwrap(), &mut sim),
        Err(Error::Verify)
    );

    let stats = service.stats();
    // 3 + 1 written and 2 erased; 48 + 16 + 3 + 1 pages.
    assert_eq!(stats.erased_sectors, 6);
    assert_eq!(stats.programmed_pages, 68);
    assert_eq!((stats.units, stats.no_peer, sim.ran), (74, 74, 74));
    assert_eq!(stats.errors[Error::Verify as usize], 1);
    assert_eq!(sim.outside, 0);
}

#[test]
fn refused_ranges_and_contexts_touch_nothing() {
    let mut cells = vec![0xff; SECTOR_BYTES];
    let mut sim = Sim::new(&mut cells, BASE);
    let mut service = Service::new();
    let data = pattern(2, 1);
    let one = &data[..SECTOR_BYTES];
    let private = Part::Private;
    let refused = |job: Result<Job<'_>, Error>| job.map(|_| ()).err();
    assert_eq!(
        refused(service.write(&sim, private, 1, one)),
        Some(Error::Invalid)
    );
    assert_eq!(
        refused(service.write(&sim, private, 0, &data[1..SECTOR_BYTES])),
        Some(Error::Invalid)
    );
    assert_eq!(
        refused(service.write(&sim, private, 0, &[])),
        Some(Error::Invalid)
    );
    assert_eq!(
        refused(service.program(&sim, private, 128, &data[..256])),
        Some(Error::Invalid)
    );
    assert_eq!(
        refused(service.write(&sim, private, private.size(), one)),
        Some(Error::Range)
    );
    assert_eq!(
        refused(service.write(&sim, private, private.size() - SECTOR, &data)),
        Some(Error::Range)
    );
    assert_eq!(
        refused(service.erase(&sim, private, 0xffff_f000, 2 * SECTOR)),
        Some(Error::Range)
    );
    assert_eq!(
        refused(service.erase(&sim, Part::Firmware, 0, SECTOR)),
        Some(Error::ReadOnly)
    );
    assert_eq!(
        refused(service.write(&sim, Part::Reserved, 0, one)),
        Some(Error::ReadOnly)
    );
    sim.context_ok = false;
    assert_eq!(
        refused(service.write(&sim, private, 0, one)),
        Some(Error::Context)
    );
    assert_eq!(sim.ran, 0);
    let stats = service.stats();
    assert_eq!(stats.jobs, 0);
    assert_eq!(stats.errors, [4, 3, 2, 0, 1, 0, 0]);
    assert_eq!(stats.last_error, Some(Error::Context));
}

#[test]
fn the_other_core_is_held_for_every_unit_or_nothing_happens() {
    let mut cells = vec![0xff; 2 * SECTOR_BYTES];
    let mut sim = Sim::new(&mut cells, BASE);
    let mut service = Service::new();
    let data = pattern(2, 11);
    sim.peer = Peer::Running;
    assert_eq!(write(&mut service, &mut sim, 0, &data), Ok(()));
    assert_eq!((sim.ran, sim.exposed), (34, 0));
    assert!(!sim.paused());
    assert_eq!(service.stats().no_peer, 0);

    sim.peer = Peer::Deaf;
    let before = sim.now_us();
    assert_eq!(write(&mut service, &mut sim, 0, &data), Err(Error::Busy));
    assert!(sim.now_us() - before >= PAUSE_US);
    assert_eq!(sim.ran, 34);
    assert_eq!(sim.cells(), &data[..]);
    assert!(!sim.paused());
}

#[test]
fn a_write_waits_for_dma_and_gives_up_without_touching_the_flash() {
    let mut cells = vec![0xff; SECTOR_BYTES];
    let mut sim = Sim::new(&mut cells, BASE);
    let mut service = Service::new();
    let data = pattern(1, 5);
    // The radio loading its firmware from flash for 5 ms.
    sim.dma(4, [CTRL | 4 << 13, FLASH, PIO, 100, 100], 5_000);
    assert_eq!(write(&mut service, &mut sim, 0, &data), Ok(()));
    let stats = service.stats();
    assert_eq!(stats.dma_waits, 1);
    assert!(stats.dma_wait_max_us >= 4_000);

    sim.dma(4, [CTRL | 4 << 13, FLASH, PIO, 100, 100], u64::MAX);
    assert_eq!(write(&mut service, &mut sim, 0, &data), Err(Error::Busy));
    let stats = service.stats();
    assert_eq!(stats.dma_refusals[Reason::Busy as usize], 1);
    assert_eq!(stats.dma_last_channels, 1 << 4);

    // A chain is refused although its channels only see SRAM.
    sim.dma(4, [dma::CTRL_EN | 5 << 13, SRAM, PIO, 0, 4], 0);
    assert_eq!(write(&mut service, &mut sim, 0, &data), Err(Error::Busy));
    assert_eq!(service.stats().dma_refusals[Reason::Chained as usize], 1);
    sim.dma(4, [0; 5], 0);

    sim.guarded = false;
    assert_eq!(write(&mut service, &mut sim, 0, &data), Err(Error::Busy));
    assert_eq!(service.stats().dma_refusals[Reason::Unguarded as usize], 1);
    assert_eq!(sim.ran, 17);
}

#[test]
fn a_rule_that_breaks_after_the_pause_is_tried_again() {
    let mut cells = vec![0xff; SECTOR_BYTES];
    let mut sim = Sim::new(&mut cells, BASE);
    sim.peer = Peer::Running;
    sim.late_hazards = 1;
    let mut service = Service::new();
    let data = pattern(1, 5);
    assert_eq!(write(&mut service, &mut sim, 0, &data), Ok(()));
    let stats = service.stats();
    assert_eq!((stats.dma_rechecks, stats.units), (1, 17));
    assert_eq!(sim.cells(), &data[..]);
    assert!(!sim.paused());
}

#[test]
fn a_rule_that_stays_broken_after_the_pause_releases_everything() {
    let log = Mutex::new(String::new());
    let client = Probe {
        name: 'a',
        log: &log,
        refuses: false,
    };
    let mut cells = vec![0xff; SECTOR_BYTES];
    let mut sim = Sim::new(&mut cells, BASE);
    sim.peer = Peer::Running;
    sim.late_hazards = u32::MAX;
    let mut service = Service::new();
    assert_eq!(service.register(&client), Ok(()));
    let data = pattern(1, 5);
    assert_eq!(write(&mut service, &mut sim, 0, &data), Err(Error::Busy));
    assert!(!sim.paused());
    assert_eq!(*log.lock().unwrap(), "aA");
    assert_eq!(sim.ran, 0);
    assert!(erased(sim.cells()));
    let stats = service.stats();
    assert!(stats.dma_rechecks > 1);
    assert_eq!(stats.dma_refusals[Reason::Busy as usize], 1);
}

#[test]
fn a_job_whose_staged_sector_was_replaced_fails_and_touches_nothing_more() {
    let data = pattern(2, 17);
    let (first, second) = data.split_at(SECTOR_BYTES);
    // The job in between is a write of a sector, or a program of one page.
    for short in [false, true] {
        let mut cells = vec![0xff; 2 * SECTOR_BYTES];
        let mut sim = Sim::new(&mut cells, BASE);
        let mut service = Service::new();
        let mut a = service.write(&sim, Part::Private, 0, first).unwrap();
        assert_eq!(service.step(&mut a, &mut sim), Ok(Progress::Unit));
        let b = if short {
            service.program(&sim, Part::Private, SECTOR, &second[..256])
        } else {
            service.write(&sim, Part::Private, SECTOR, second)
        };
        assert_eq!(run(&mut service, b.unwrap(), &mut sim), Ok(()));
        let ran = sim.ran;
        assert_eq!(service.step(&mut a, &mut sim), Err(Error::Busy));
        assert_eq!(sim.ran, ran);
        assert_eq!((a.done(), a.touched(), a.at_boundary()), (0, true, true));
        assert!(erased(sector(sim.cells(), 0)));
    }
}

#[test]
fn the_ends_of_both_volumes_are_written_and_nothing_else() {
    let mut cells = vec![0xff; FLASH_BYTES as usize];
    let mut sim = Sim::new(&mut cells, 0);
    let mut service = Service::new();
    let data = pattern(1, 19);
    let mut written = Vec::new();
    for part in [Part::Public, Part::Private] {
        for offset in [0, part.size() - SECTOR] {
            let job = service.write(&sim, part, offset, &data).unwrap();
            assert_eq!(run(&mut service, job, &mut sim), Ok(()));
            written.push((part.offset() + offset) as usize / SECTOR_BYTES);
        }
    }
    for (number, cells) in sim.cells().chunks(SECTOR_BYTES).enumerate() {
        if written.contains(&number) {
            assert_eq!(cells, &data[..], "{number}");
        } else {
            assert!(erased(cells), "{number}");
        }
    }
    assert_eq!((sim.outside, sim.misaligned), (0, 0));
}

#[test]
fn a_torn_unit_harms_only_its_own_sector() {
    let old = vec![0x55; 3 * SECTOR_BYTES];
    let new = pattern(1, 3);
    // Inside the erase of the middle sector, and inside a page of its program.
    for cut in [0, 1, 4_095, 4_096, 4_200, 8_191] {
        for seed in 1..8 {
            let mut cells = old.clone();
            let mut sim = Sim::new(&mut cells, BASE);
            sim.cut_power_after(cut);
            sim.tear(seed);
            let result = write(&mut Service::new(), &mut sim, SECTOR, &new);
            assert!(result.is_err(), "{cut} {seed}");
            assert_eq!(sector(sim.cells(), 0), sector(&old, 0));
            assert_eq!(sector(sim.cells(), 2), sector(&old, 2));
            // Neither old nor erased: the torn mode did leave its own bits.
            if cut == 1 {
                let torn = sector(sim.cells(), 1);
                assert!(torn.iter().any(|&byte| byte != 0x55 && byte != 0xff));
            }
        }
    }
}

#[test]
fn progress_names_the_whole_sectors_and_a_touched_one() {
    let mut cells = vec![0xff; 2 * SECTOR_BYTES];
    let mut sim = Sim::new(&mut cells, BASE);
    let mut service = Service::new();
    let data = pattern(2, 13);
    // A cell that does not program, in the second sector.
    let bad = SECTOR_BYTES + 100;
    let mut wanted = data.clone();
    wanted[bad] &= 0xfe;
    sim.stuck = Some(BASE + bad as u32);
    let mut job = service.write(&sim, Part::Private, 0, &wanted).unwrap();
    let error = loop {
        match service.step(&mut job, &mut sim) {
            Ok(progress) => assert_ne!(progress, Progress::Done),
            Err(error) => break error,
        }
    };
    assert_eq!(error, Error::Verify);
    assert_eq!((job.done(), job.touched()), (SECTOR, true));
    assert!(job.at_boundary());
    // A failed job stays failed and is counted once.
    assert_eq!(service.step(&mut job, &mut sim), Err(Error::Verify));
    assert_eq!(service.stats().errors[Error::Verify as usize], 1);
    assert_eq!(sector(sim.cells(), 0), sector(&wanted, 0));
    sim.stuck = None;

    // DMA that starts between the sectors: nothing of the second is touched.
    for (steps, touched) in [(17, false), (18, true)] {
        sim.dma(4, [0; 5], 0);
        let mut job = service.write(&sim, Part::Private, 0, &data).unwrap();
        for _ in 0..steps {
            assert!(service.step(&mut job, &mut sim).is_ok());
        }
        assert_eq!(job.at_boundary(), !touched);
        sim.dma(4, [CTRL | 4 << 13, FLASH, PIO, 1, 1], u64::MAX);
        assert_eq!(service.step(&mut job, &mut sim), Err(Error::Busy));
        assert_eq!((job.done(), job.touched()), (SECTOR, touched));
    }
}

#[test]
fn a_power_cut_harms_only_the_sector_in_progress() {
    let old = vec![0x55; 3 * SECTOR_BYTES];
    let new = pattern(2, 3);
    // One sector is 4,096 bytes erased and 4,096 programmed.
    for cut in (0..=16_384)
        .step_by(512)
        .chain([1, 4_095, 8_191, 8_193, 16_383])
    {
        let mut cells = old.clone();
        let mut sim = Sim::new(&mut cells, BASE);
        sim.cut_power_after(cut);
        let result = write(&mut Service::new(), &mut sim, 0, &new);
        assert_eq!(result.is_ok(), cut >= 16_384, "{cut}");
        let cells = sim.cells();
        if cut == 0 {
            assert_eq!(sector(cells, 0), sector(&old, 0));
        }
        if cut >= 8_192 {
            assert_eq!(sector(cells, 0), sector(&new, 0), "{cut}");
        }
        if cut <= 8_192 {
            assert_eq!(sector(cells, 1), sector(&old, 1), "{cut}");
        }
        assert_eq!(sector(cells, 2), sector(&old, 2), "{cut}");
    }
}

struct Probe<'a> {
    name: char,
    log: &'a Mutex<String>,
    refuses: bool,
}

impl Client for Probe<'_> {
    fn quiesce(&self, _deadline_us: u64) -> bool {
        self.log.lock().unwrap().push(self.name);
        !self.refuses
    }

    fn resume(&self) {
        self.log
            .lock()
            .unwrap()
            .push(self.name.to_ascii_uppercase());
    }
}

#[test]
fn clients_stop_in_order_and_resume_in_reverse() {
    let log = Mutex::new(String::new());
    let probe = |name, refuses| Probe {
        name,
        log: &log,
        refuses,
    };
    let (a, b, c, d) = (
        probe('a', false),
        probe('b', false),
        probe('c', false),
        probe('d', false),
    );
    let no = probe('n', true);
    let mut cells = vec![0xff; SECTOR_BYTES];
    let mut sim = Sim::new(&mut cells, BASE);

    let mut service = Service::new();
    for client in [&a, &b, &c, &d] {
        assert_eq!(service.register(client), Ok(()));
    }
    assert_eq!(service.register(&a), Err(Error::Busy));
    let job = service.erase(&sim, Part::Private, 0, SECTOR).unwrap();
    assert_eq!(run(&mut service, job, &mut sim), Ok(()));
    assert_eq!(*log.lock().unwrap(), "abcdDCBA");

    log.lock().unwrap().clear();
    let mut service = Service::new();
    assert_eq!(service.register(&a), Ok(()));
    assert_eq!(service.register(&no), Ok(()));
    assert_eq!(service.register(&c), Ok(()));
    let job = service.erase(&sim, Part::Private, 0, SECTOR).unwrap();
    assert_eq!(run(&mut service, job, &mut sim), Err(Error::Client));
    assert_eq!(*log.lock().unwrap(), "anA");
    assert_eq!(sim.ran, 1);
}
