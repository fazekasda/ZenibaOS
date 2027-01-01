extern crate std;

use std::vec::Vec;

use super::*;

/// A clock in nanoseconds, and code that takes `cost` for a unit of fuel until
/// `slow_from`, and ten times that from then on.
struct Code {
    now_ns: core::cell::Cell<u64>,
    cost: u64,
    slow_from: u64,
}

impl Code {
    fn new(cost: u64) -> Self {
        Self {
            now_ns: 0.into(),
            cost,
            slow_from: u64::MAX,
        }
    }

    fn run(&self, units: u32) {
        let mut now = self.now_ns.get();
        for _ in 0..units {
            now += match now >= self.slow_from {
                true => self.cost * 10,
                false => self.cost,
            };
        }
        self.now_ns.set(now);
    }

    /// One slice of a process that never stops, and how long it took in µs.
    fn slice(&self, fuel: &mut Fuel) -> u64 {
        let start = self.now_ns.get();
        let stopped: Option<()> = slice(
            fuel,
            || self.now_ns.get() / 1_000,
            |units| {
                self.run(units);
                ControlFlow::Continue(())
            },
        );
        assert_eq!(stopped, None);
        (self.now_ns.get() - start) / 1_000
    }
}

#[test]
fn fuel_falls_at_once_and_rises_slowly() {
    let mut fuel = Fuel::new();
    fuel.learn(CHUNK_US);
    assert_eq!(fuel.units(), 200);
    fuel.learn(CHUNK_US * 4);
    assert_eq!(fuel.units(), 50);
    fuel.learn(1);
    assert_eq!(fuel.units(), 100);
    fuel.learn(u64::MAX);
    assert_eq!(fuel.units(), 16);
    for _ in 0..40 {
        fuel.learn(0);
    }
    assert_eq!(fuel.units(), 200);
}

#[test]
fn a_slice_of_steady_code_takes_half_the_limit() {
    // From 20 ns to 2 µs for a unit.
    for cost in [20, 100, 500, 2_000] {
        let code = Code::new(cost);
        let mut fuel = Fuel::new();
        for _ in 0..8 {
            code.slice(&mut fuel);
        }
        let took = code.slice(&mut fuel);
        assert!(
            (LAST_START_US..=LAST_START_US + 2 * CHUNK_US).contains(&took),
            "{cost} ns: {took} µs"
        );
    }
}

#[test]
fn code_that_gets_ten_times_slower_keeps_the_limit() {
    // Up to the 12 µs for a unit that are estimated for code in PSRAM, and
    // beyond.
    for cost in [20, 100, 500, 2_000, 5_000, 9_000, 12_000, 15_000, 30_000] {
        let mut worst = 0;
        // The slowdown starts at every 10 µs of a slice, also inside a chunk.
        for after_us in (0..SLICE_US).step_by(10) {
            let mut code = Code::new(cost);
            let mut fuel = Fuel::new();
            for _ in 0..8 {
                code.slice(&mut fuel);
            }
            code.slow_from = code.now_ns.get() + after_us * 1_000;
            worst = worst.max(code.slice(&mut fuel));
            // And the next one, which is slow from its start.
            worst = worst.max(code.slice(&mut fuel));
        }
        assert!(worst <= SLICE_US, "{cost} ns: {worst} µs");
    }
}

#[test]
fn the_last_chunk_is_short_however_much_slower_the_code_gets() {
    // Fast code, then 12.9 µs a unit: up to 600 times slower.
    for (fast, after_us) in [20, 300, 1_000]
        .into_iter()
        .flat_map(|fast| (0..SLICE_US).step_by(10).map(move |at| (fast, at)))
    {
        let code = Code::new(fast);
        let mut fuel = Fuel::new();
        code.slice(&mut fuel);
        let from = code.now_ns.get() + after_us * 1_000;
        let start = code.now_ns.get();
        let _: Option<()> = slice(
            &mut fuel,
            || code.now_ns.get() / 1_000,
            |units| {
                let cost = if code.now_ns.get() >= from {
                    12_900
                } else {
                    fast
                };
                code.now_ns.set(code.now_ns.get() + u64::from(units) * cost);
                ControlFlow::Continue(())
            },
        );
        assert!((code.now_ns.get() - start) / 1_000 <= SLICE_US);
    }
}

#[test]
fn a_slice_ends_when_the_process_does_or_the_clock_stands() {
    let mut fuel = Fuel::new();
    let mut runs = 0;
    let stopped = slice(
        &mut fuel,
        || 7,
        |_| {
            runs += 1;
            match runs {
                3 => ControlFlow::Break("waits"),
                _ => ControlFlow::Continue(()),
            }
        },
    );
    assert_eq!((stopped, runs), (Some("waits"), 3));

    let mut runs = 0;
    let stopped: Option<()> = slice(
        &mut fuel,
        || u64::MAX,
        |_| {
            runs += 1;
            ControlFlow::Continue(())
        },
    );
    assert_eq!((stopped, runs), (None, 1024));
}

/// The core of the background processes: `busy` processes that never stop, and
/// work below them that runs whenever they rest.
struct Core {
    job_us: u64,
    /// The longest time between two starts of one process.
    longest_us: u64,
    slices: [u32; 3],
}

fn core(busy: usize, jobs: u32, from: u64, for_us: u64) -> Core {
    let mut turns = Turns::<3>::new();
    let mut fuel = [Fuel::new(); 3];
    let code = Code::new(100);
    let mut out = Core {
        job_us: 0,
        longest_us: 0,
        slices: [0; 3],
    };
    let mut started: [Option<u64>; 3] = [None; 3];
    let mut now = from;
    let mut left = u64::from(jobs) * (for_us / 3);
    while now - from < for_us {
        let ready = core::array::from_fn(|at| at < busy);
        match turns.next(ready, now, None, None) {
            Next::Run(at) => {
                if let Some(before) = started[at].replace(now) {
                    out.longest_us = out.longest_us.max(now - before);
                }
                out.slices[at] += 1;
                now += code.slice(&mut fuel[at]);
                turns.ran(at, false, left > 0, now);
            }
            Next::Rest { until_us } => {
                let until = until_us.unwrap_or(from + for_us).min(from + for_us);
                let work = left.min(until - now);
                left -= work;
                out.job_us += work;
                now = until;
            }
        }
    }
    out
}

#[test]
fn a_job_gets_half_and_no_process_waits_long() {
    for busy in 0..=3 {
        for jobs in 0..=2 {
            let core = core(busy, jobs, 0, 3_000_000);
            if jobs > 0 {
                let wanted = u64::from(jobs) * 1_000_000;
                assert!(core.job_us >= wanted.min(1_500_000), "{busy} {jobs}");
            }
            // With up to two processes, which is what there is.
            if busy <= 2 {
                assert!(core.longest_us <= 20_000, "{busy} {jobs}");
            }
            let mine = &core.slices[..busy];
            let (most, fewest) = (mine.iter().max(), mine.iter().min());
            assert!(most.zip(fewest).is_none_or(|(m, f)| m - f <= 1), "{mine:?}");
        }
    }
}

#[test]
fn turns_go_on_near_the_end_of_time() {
    let core = core(2, 1, u64::MAX - 10_000_000, 1_000_000);
    assert!(core.slices[0] > 10 && core.job_us > 100_000);

    let mut turns = Turns::<2>::new();
    turns.ran(0, true, true, u64::MAX - 1);
    let rest = Next::Rest {
        until_us: Some(u64::MAX),
    };
    assert_eq!(turns.next([true, true], u64::MAX - 1, None, None), rest);
    // A deadline is seen to, also while the task gives way.
    let earlier = Next::Rest { until_us: Some(7) };
    assert_eq!(
        turns.next([true, true], u64::MAX - 1, Some(7), None),
        earlier
    );
    assert_eq!(turns.next([true, true], u64::MAX, None, None), Next::Run(1));
    assert_eq!(micros(Time(u64::MAX)), u64::MAX);
}

#[test]
fn a_process_that_polls_waits_and_the_task_sleeps_to_the_earliest_time() {
    let mut turns = Turns::<2>::new();
    assert_eq!(turns.next([true, true], 0, None, None), Next::Run(0));
    turns.ran(0, true, false, 100);
    // The other one goes on meanwhile.
    assert_eq!(turns.next([true, true], 100, None, None), Next::Run(1));
    turns.ran(1, false, false, 200);
    let mut seen = Vec::new();
    for wake in [None, Some(500), Some(5_000)] {
        seen.push(turns.next([true, false], 200, wake, None));
    }
    let until = |us| Next::Rest { until_us: Some(us) };
    assert_eq!(seen, [until(1_100), until(500), until(1_100)]);
    assert_eq!(turns.next([true, false], 1_100, None, None), Next::Run(0));
    assert_eq!(
        turns.next([false, false], 1_100, None, None),
        Next::Rest { until_us: None }
    );
}

#[test]
fn the_task_gets_a_past_time_only_for_what_it_sees_to_without_a_slice() {
    let times = [
        None,
        Some(0),
        Some(999),
        Some(1_000),
        Some(2_000),
        Some(9_000),
    ];
    for (others_wait, polls, ready, now) in [false, true]
        .into_iter()
        .flat_map(|o| [false, true].map(|p| (o, p)))
        .flat_map(|(o, p)| [false, true].map(|r| (o, p, r)))
        .flat_map(|(o, p, r)| [1_000, 1_500, 2_000, 6_000, 7_000].map(|n| (o, p, r, n)))
    {
        let mut turns = Turns::<1>::new();
        turns.ran(0, polls, others_wait, 1_000);
        for wake in times {
            for load in times {
                if let Next::Rest {
                    until_us: Some(until),
                } = turns.next([ready], now, wake, load)
                {
                    assert!(
                        until > now || wake == Some(until),
                        "{wake:?} {load:?} {now}"
                    );
                }
            }
        }
    }
}
