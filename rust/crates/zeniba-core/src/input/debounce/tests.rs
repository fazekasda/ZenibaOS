//! The debouncing cases of `test/host_tests.c` and `test/input_tests.c` of
//! `experiment/board-services`, as tables. Times are in microseconds.

extern crate std;

use std::vec::Vec;

use super::*;

const S: u64 = SETTLE_US;

/// What happens, in order.
#[derive(Clone, Copy)]
enum Step {
    /// One clean edge with its interrupt: down or up.
    Down(u64),
    Up(u64),
    /// Both latches, and the level read after them.
    Both(bool, u64),
    /// An interrupt with one latch: the latch, the level read.
    One(Edge, bool, u64),
    /// A look at the pin with no latch set.
    Look(bool, u64),
    /// Like `Down` and `Up`, after interrupts were off from the second time.
    DownLate(u64, u64),
    UpLate(u64, u64),
}
use Step::*;

fn apply(d: &mut Debouncer, button: Button, step: Step) {
    let press = |down| if down { Edge::Press } else { Edge::Release };
    match step {
        Down(at) => d.edge(button, Latched::One(Edge::Press), true, Micros(at), None),
        Up(at) => d.edge(button, Latched::One(Edge::Release), false, Micros(at), None),
        Both(down, at) => d.edge(button, Latched::Several, down, Micros(at), None),
        One(latch, down, at) => d.edge(button, Latched::One(latch), down, Micros(at), None),
        Look(down, at) => d.level(button, down, Micros(at)),
        DownLate(at, off) => {
            let latched = Latched::One(press(true));
            d.edge(button, latched, true, Micros(at), Some(Micros(off)));
        }
        UpLate(at, off) => {
            let latched = Latched::One(press(false));
            d.edge(button, latched, false, Micros(at), Some(Micros(off)));
        }
    }
}

/// Runs the steps on a button that starts held or not and returns all events as
/// edges with their times.
fn run(held: bool, steps: &[Step]) -> Vec<(Edge, u64)> {
    let button = Button::Home;
    let set = if held {
        ButtonSet::of(&[button])
    } else {
        ButtonSet::EMPTY
    };
    let mut d = Debouncer::new(set, Micros(0));
    let mut out = Vec::new();
    for &step in steps {
        apply(&mut d, button, step);
    }
    while let Some(event) = d.next() {
        assert_eq!(event.button, button);
        out.push((event.edge, event.at.0));
    }
    out
}

const P: Edge = Edge::Press;
const R: Edge = Edge::Release;

#[test]
fn basic() {
    // Accepted exactly SETTLE_US after the edge, not before.
    assert_eq!(run(false, &[Down(1000), Look(true, 1000 + S - 1)]), []);
    assert_eq!(run(false, &[Down(1000), Look(true, 1000 + S)]), [(P, 1000)]);
    let release = [Down(1000), Look(true, 1000 + S), Up(20_000)];
    assert_eq!(run(false, &release), [(P, 1000)]);
    assert_eq!(
        run(false, &[&release[..], &[Look(false, 20_000 + S)]].concat()),
        [(P, 1000), (R, 20_000)]
    );
    // Held at the start: no press.
    assert_eq!(run(true, &[Look(true, 10 * S)]), []);
    // A change no latch told of counts from the look, and its latch, taken
    // later, is known already.
    assert_eq!(
        run(false, &[Look(true, 5000), Look(true, 5000 + S), Down(7500)]),
        [(P, 5000)]
    );
}

#[test]
fn buttons_are_independent() {
    let mut d = Debouncer::new(ButtonSet::EMPTY, Micros(0));
    apply(&mut d, Button::A, Down(1000));
    apply(&mut d, Button::Down, Down(2000));
    apply(&mut d, Button::A, Look(true, 1000 + S));
    apply(&mut d, Button::Down, Look(true, 1000 + S));
    assert_eq!(d.deadline(), Some(Micros(2000 + S)));
    assert_eq!(d.next().map(|e| (e.button, e.edge)), Some((Button::A, P)));
    assert_eq!(d.next(), None);
    assert_eq!(d.held(), ButtonSet::of(&[Button::A]));
    apply(&mut d, Button::Down, Look(true, 2000 + S));
    assert_eq!(d.next().map(|e| e.button), Some(Button::Down));
    assert_eq!(d.held(), ButtonSet::of(&[Button::A, Button::Down]));
    assert_eq!(d.deadline(), None);
}

#[test]
fn events_of_all_buttons_come_in_the_order_of_their_edges() {
    let mut d = Debouncer::new(ButtonSet::EMPTY, Micros(0));
    apply(&mut d, Button::Down, Down(9000));
    apply(&mut d, Button::Home, Down(1000));
    apply(&mut d, Button::Down, Look(true, 20_000));
    apply(&mut d, Button::Home, Look(true, 20_000));
    assert_eq!(d.next().map(|e| e.button), Some(Button::Home));
    assert_eq!(d.next().map(|e| e.button), Some(Button::Down));
}

#[test]
fn bounce() {
    // Five edges 300 us apart, the last one down at 1300.
    let press = [
        Down(100),
        Look(true, 150),
        Up(400),
        Down(700),
        Up(1000),
        Down(1300),
        Look(true, 1400),
        Look(true, 1300 + S),
    ];
    assert_eq!(run(false, &press), [(P, 1300)]);
    // A short up level while held is no release.
    assert_eq!(
        run(true, &[Up(50_000), Down(50_500), Look(true, 60_000)]),
        []
    );
    // A bouncing release gives one.
    let release = [Up(70_000), Down(70_200), Up(70_400)];
    assert_eq!(
        run(
            true,
            &[&release[..], &[Look(false, 70_400 + S - 1)]].concat()
        ),
        []
    );
    assert_eq!(
        run(
            true,
            &[
                &release[..],
                &[Look(false, 70_400 + S), Look(false, 90_000)]
            ]
            .concat()
        ),
        [(R, 70_400)]
    );
}

#[test]
fn glitches_are_no_press() {
    // A down level of SETTLE_US - 1 between two looks, and with a look inside.
    assert_eq!(
        run(
            false,
            &[Down(10_000), Up(10_000 + S - 1), Look(false, 50_000)]
        ),
        []
    );
    assert_eq!(
        run(
            false,
            &[
                Down(60_000),
                Look(true, 61_000),
                Up(61_500),
                Look(false, 70_000)
            ]
        ),
        []
    );
    // Pulses that add up to more than SETTLE_US.
    let train: Vec<Step> = (0..10)
        .flat_map(|k| [Down(80_000 + 1600 * k), Up(81_500 + 1600 * k)])
        .chain([Look(false, 200_000)])
        .collect();
    assert_eq!(run(false, &train), []);
    // Both latches with the level up, or with the level down while held.
    assert_eq!(
        run(false, &[Both(false, 200_000), Look(false, 210_000)]),
        []
    );
    assert_eq!(run(true, &[Both(true, 5000), Look(true, 9000)]), []);
}

#[test]
fn coalesced_latches_hide_when() {
    // Down at 1000, the edges at 2999 and 3001 in one interrupt, up at 3100.
    let review = [Down(1000), Both(true, 3002), Up(3100), Look(false, 30_000)];
    assert_eq!(run(false, &review), []);
    let with_looks = [
        Down(1000),
        Look(true, 2500),
        Both(true, 3002),
        Look(true, 3050),
        Up(3100),
        Look(false, 30_000),
    ];
    assert_eq!(run(false, &with_looks), []);
    // A look found the release before its interrupt ran.
    let late = [Down(1000), Look(false, 3002), Up(3003), Look(false, 30_000)];
    assert_eq!(run(false, &late), []);
    // The latch and the level disagree. The next latch is known already.
    let disagrees = [One(P, false, 1000), Up(1001), Look(false, 30_000)];
    assert_eq!(run(false, &disagrees), []);
    // The new level counts from the resynchronisation.
    let after = [Down(1000), Both(true, 3002)];
    assert_eq!(
        run(false, &[&after[..], &[Look(true, 3002 + S - 1)]].concat()),
        []
    );
    assert_eq!(
        run(false, &[&after[..], &[Look(true, 3002 + S)]].concat()),
        [(P, 3002)]
    );
    // A tap that was seen to settle keeps its press.
    let tap = [Down(1000), Look(true, 3500), Both(false, 50_000)];
    assert_eq!(
        run(false, &[&tap[..], &[Look(false, 50_000 + S - 1)]].concat()),
        [(P, 1000)]
    );
    assert_eq!(
        run(false, &[&tap[..], &[Look(false, 50_000 + S)]].concat()),
        [(P, 1000), (R, 50_000)]
    );
}

#[test]
fn between_two_looks() {
    let tap = [(P, 10_000), (R, 10_000 + S)];
    assert_eq!(
        run(
            false,
            &[Down(10_000), Up(10_000 + S), Look(false, 10_000 + 2 * S)]
        ),
        tap
    );
    // Bounce on both edges and a long gap.
    let bouncy = [
        Down(100_000),
        Up(100_200),
        Down(100_400),
        Up(140_000),
        Down(140_150),
        Up(140_300),
        Look(false, 300_000),
    ];
    assert_eq!(run(false, &bouncy), [(P, 100_400), (R, 140_300)]);
    // Released and pressed again while held.
    let again = [Up(100_000), Down(103_000), Look(true, 106_000)];
    assert_eq!(run(true, &again), [(R, 100_000), (P, 103_000)]);
}

#[test]
fn interrupts_off() {
    // Pressed while they were off and held: a press once it lasted.
    let held = [DownLate(400_000, 100_000), Look(true, 400_000 + S)];
    assert_eq!(run(false, &held), [(P, 400_000)]);
    // A press that had lasted before they went off is kept, though nothing had
    // looked at it, and its release counts from the late interrupt.
    let released = [
        Down(1000),
        UpLate(400_000, 100_000),
        Look(false, 400_000 + S),
    ];
    assert_eq!(run(false, &released), [(P, 1000), (R, 400_000)]);
    // One that had not lasted is not measured to the late interrupt.
    let short = [Down(99_000), UpLate(400_000, 100_000), Look(false, 500_000)];
    assert_eq!(run(false, &short), []);
    // Recorded after they were on again: judged as usual.
    let after = [
        Down(200_000),
        UpLate(210_000, 100_000),
        Look(false, 300_000),
    ];
    assert_eq!(run(false, &after), [(P, 200_000), (R, 210_000)]);
}

#[test]
fn a_time_without_interrupts_is_only_for_its_own_edges() {
    // Home down at 1000, a flash change from 1500 with no latch at its end, the
    // release long after it: judged as usual.
    let after = [Down(1000), Up(201_000), Look(false, 300_000)];
    assert_eq!(run(false, &after), [(P, 1000), (R, 201_000)]);
}

#[test]
fn a_fall_in_the_microsecond_that_interrupts_go_off() {
    // Recorded at the same time as the start, and up again soon after, seen only
    // at the end of an erase. Nothing says that it lasted.
    let glitch = [
        Down(100_000),
        UpLate(500_000, 100_000),
        Look(false, 600_000),
    ];
    assert_eq!(run(false, &glitch), []);
}

#[test]
fn two_times_without_interrupts_in_a_row() {
    // Pressed during the first, released during the second, with 50 ms between.
    let tap = [
        DownLate(400_000, 1000),
        UpLate(850_000, 450_000),
        Look(false, 900_000),
    ];
    assert_eq!(run(false, &tap), [(P, 400_000), (R, 850_000)]);
    // Pressed in the gap, less than SETTLE_US before the second.
    let short = [
        Down(400_100),
        UpLate(850_000, 400_500),
        Look(false, 900_000),
    ];
    assert_eq!(run(false, &short), []);
    // Pressed in the gap and held over the second: judged as usual.
    let held = [Down(400_100), Up(900_000), Look(false, 910_000)];
    assert_eq!(run(false, &held), [(P, 400_100), (R, 900_000)]);
}

#[test]
fn taps_keep_their_times() {
    let steps: Vec<Step> = (0..3)
        .flat_map(|k| [Down(1000 + 6000 * k), Up(4000 + 6000 * k)])
        .chain([Look(false, 30_000)])
        .collect();
    assert_eq!(
        run(false, &steps),
        [
            (P, 1000),
            (R, 4000),
            (P, 7000),
            (R, 10_000),
            (P, 13_000),
            (R, 16_000)
        ]
    );
}

#[test]
fn a_full_queue_drops_whole_taps() {
    let button = Button::B;
    let fit = QUEUE as u64 / 2;
    let mut d = Debouncer::new(ButtonSet::EMPTY, Micros(0));
    for k in 0..10 {
        apply(&mut d, button, Down(1000 + 6000 * k));
        apply(&mut d, button, Up(4000 + 6000 * k));
    }
    apply(&mut d, button, Look(false, 100_000));
    assert_eq!(u64::from(d.lost()), 10 - fit);
    for k in 10 - fit..10 {
        assert_eq!(
            d.next().map(|e| (e.edge, e.at.0)),
            Some((P, 1000 + 6000 * k))
        );
        assert_eq!(
            d.next().map(|e| (e.edge, e.at.0)),
            Some((R, 4000 + 6000 * k))
        );
    }
    assert_eq!(d.next(), None);
}

#[test]
fn a_full_queue_that_starts_with_a_release() {
    // Held at the start, released, then six taps.
    let steps: Vec<Step> = [Up(1000)]
        .into_iter()
        .chain((0..6).flat_map(|k| [Down(4000 + 6000 * k), Up(7000 + 6000 * k)]))
        .chain([Look(false, 100_000)])
        .collect();
    let out = run(true, &steps);
    assert_eq!(out.first(), Some(&(R, 1000)));
    assert_eq!(out.len(), 7);
    let taps = out.get(1..).unwrap_or_default();
    for (pair, k) in taps.chunks(2).zip(3..) {
        assert_eq!(pair, [(P, 4000 + 6000 * k), (R, 7000 + 6000 * k)]);
    }
}

#[test]
fn long_times_do_not_wrap() {
    // Left alone and held for longer than 32 bits of microseconds (71 minutes).
    let hour = 60 * 60 * 1_000_000;
    let steps = [
        Down(5 * hour),
        Look(true, 5 * hour + S),
        Up(8 * hour),
        Look(false, 8 * hour + S),
    ];
    assert_eq!(run(false, &steps), [(P, 5 * hour), (R, 8 * hour)]);
    // A level one 32-bit wrap old is not taken for a new one.
    let wrap = 1 << 32;
    assert_eq!(
        run(false, &[Down(1000), Look(true, 1000 + wrap)]),
        [(P, 1000)]
    );
}
