extern crate std;

use std::collections::BTreeSet;
use std::vec::Vec;

use super::*;

const SLOTS: [Slot; 3] = [Slot::Foreground, Slot::Background0, Slot::Background1];

/// Every state that starts and ends can reach, with foreground arenas of the
/// sizes `sizes`: whatever fits by the sum has a place, and no two overlap.
fn check(apps_kb: u32, sizes: &[u32]) {
    let mut seen = BTreeSet::new();
    let mut todo = Vec::new();
    todo.push([None; 3]);
    while let Some(state) = todo.pop() {
        let state: [Option<(u32, u32)>; 3] = state;
        let region = |(offset_kb, kb)| Region { offset_kb, kb };
        let used: u32 = state.iter().flatten().map(|r| r.1).sum();
        for (at, &slot) in SLOTS.iter().enumerate() {
            let arenas = || Arenas {
                apps_kb,
                taken: state.map(|r| r.map(region)),
            };
            if state[at].is_some() {
                let mut arenas = arenas();
                assert_eq!(arenas.place(slot, 1024), Err(Unplaced::Full));
                arenas.release(slot);
                let next = arenas.taken.map(|r| r.map(|r| (r.offset_kb, r.kb)));
                if seen.insert(next) {
                    todo.push(next);
                }
                continue;
            }
            let background = [BACKGROUND_ARENA_KB];
            let sizes = match slot {
                Slot::Foreground => sizes,
                _ => &background,
            };
            for &kb in sizes {
                let mut arenas = arenas();
                let placed = arenas.place(slot, kb);
                if used + kb > apps_kb {
                    assert_eq!(placed, Err(Unplaced::Full), "{state:?} {slot:?} {kb}");
                    continue;
                }
                let placed = placed.unwrap_or_else(|_| panic!("{state:?} {slot:?} {kb}"));
                // Behind the arena of the REPL and inside the room.
                assert!(placed.offset_kb >= 512 && placed.offset_kb + kb <= arenas.total_kb());
                let all: Vec<Region> = arenas.taken.iter().flatten().copied().collect();
                for (i, a) in all.iter().enumerate() {
                    assert!(all.iter().skip(i + 1).all(|&b| !a.overlaps(b)), "{all:?}");
                }
                let next = arenas.taken.map(|r| r.map(|r| (r.offset_kb, r.kb)));
                if seen.insert(next) {
                    todo.push(next);
                }
            }
        }
    }
}

#[test]
fn what_fits_by_the_sum_has_a_place_in_every_order() {
    for apps_kb in [
        256, 1023, 1024, 1500, 2047, 2048, 2500, 3000, 3072, 4096, 5000,
    ] {
        let mut sizes: Vec<u32> = (1..=apps_kb).step_by(61).collect();
        sizes.extend(
            [
                1023,
                1024,
                1025,
                2048,
                apps_kb,
                apps_kb.saturating_sub(1024),
            ]
            .iter()
            .filter(|&&kb| kb > 0 && kb <= apps_kb),
        );
        sizes.sort_unstable();
        sizes.dedup();
        check(apps_kb, &sizes);
    }
}

#[test]
fn the_repl_has_the_start_and_wrong_sizes_are_refused() {
    let mut arenas = Arenas::new(4096);
    assert_eq!(arenas.total_kb(), 4608);
    let repl = Region {
        offset_kb: 0,
        kb: 512,
    };
    assert_eq!(arenas.place(Slot::Repl, 512), Ok(repl));
    assert_eq!(arenas.place(Slot::Repl, 511), Err(Unplaced::Size));
    assert_eq!(arenas.place(Slot::Foreground, 0), Err(Unplaced::Size));
    for slot in [Slot::Background0, Slot::Background1] {
        for kb in [0, 512, 1023, 1025, 2048, u32::MAX] {
            assert_eq!(arenas.place(slot, kb), Err(Unplaced::Size));
        }
    }
    assert_eq!(
        arenas.place(Slot::Foreground, u32::MAX),
        Err(Unplaced::Full)
    );
}
