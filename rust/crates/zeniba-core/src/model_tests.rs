//! Random calls on all structures, compared with a plain model. Ids of dead
//! processes and freed entries are kept and used again.

extern crate std;

use std::collections::VecDeque;
use std::vec::Vec;

use crate::*;

/// xorshift64, so that a failure repeats.
struct Random(u64);

impl Random {
    fn below(&mut self, limit: u64) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0 % limit
    }

    fn pick<T: Copy>(&mut self, items: &[T]) -> Option<T> {
        if items.is_empty() {
            return None;
        }
        items.get(self.below(items.len() as u64) as usize).copied()
    }
}

struct ModelTimer {
    id: TimerId,
    due: Option<u64>,
    period: u64,
    fired: Option<u64>,
}

#[derive(Default)]
struct Model {
    live: Vec<ProcessId>,
    /// Open operations and their results.
    ops: Vec<(OpId, Option<Completion>)>,
    timers: Vec<ModelTimer>,
    events: Vec<(ProcessId, VecDeque<Event>, u32)>,
}

#[test]
fn random_calls_agree_with_the_model() {
    for seed in 1..=64 {
        run(seed * 0x9e37_79b9_7f4a_7c15);
    }
}

fn run(seed: u64) {
    let mut random = Random(seed);
    let mut generations = Generations::new();
    let mut operations = Operations::new();
    let mut timers = Timers::new();
    let mut events = Events::new();
    let mut model = Model::default();
    let mut processes = Vec::new();
    let mut op_ids = Vec::new();
    let mut timer_ids = Vec::new();
    let mut now = 0;

    for step in 0..4000_u32 {
        let slot = random.pick(&Slot::ALL).unwrap();
        let current = model.live.iter().copied().find(|p| p.slot() == slot);
        // Mostly a live process, sometimes one from the past.
        let process = match current {
            Some(process) if random.below(4) != 0 => process,
            _ => match random.pick(&processes) {
                Some(process) => process,
                None => {
                    let process = generations.issue(slot);
                    processes.push(process);
                    process
                }
            },
        };
        let alive = model.live.contains(&process);
        match random.below(13) {
            0 => {
                if current.is_none() {
                    let process = generations.issue(slot);
                    processes.push(process);
                    assert_eq!(operations.start(process), Ok(()));
                    assert_eq!(timers.start(process), Ok(()));
                    assert_eq!(events.start(process), Ok(()));
                    model.live.push(process);
                    model.events.push((process, VecDeque::new(), 0));
                }
            }
            1 => {
                if random.below(4) != 0 {
                    continue;
                }
                let expected = if alive { Ok(()) } else { Err(Error::Stale) };
                let accepted: Vec<Completion> = model
                    .ops
                    .iter()
                    .filter(|(id, _)| id.process() == process)
                    .filter_map(|(_, result)| *result)
                    .collect();
                match operations.close_all(process) {
                    Ok(returned) => {
                        assert!(alive);
                        // Each result carries its own step number.
                        assert_eq!(returned.iter().flatten().count(), accepted.len());
                        for result in accepted {
                            assert!(returned.contains(&Some(result)));
                        }
                    }
                    Err(error) => assert_eq!(Err(error), expected),
                }
                assert_eq!(timers.close_all(process), expected);
                assert_eq!(events.close_all(process), expected);
                model.live.retain(|p| *p != process);
                model.ops.retain(|(id, _)| id.process() != process);
                model.timers.retain(|t| t.id.process() != process);
                model.events.retain(|(p, ..)| *p != process);
            }
            2 => {
                let held = model
                    .ops
                    .iter()
                    .filter(|(id, _)| id.process() == process)
                    .count();
                let opened = operations.open(process);
                if !alive {
                    assert_eq!(opened, Err(Error::Stale));
                } else if held == OPERATIONS {
                    assert_eq!(opened, Err(Error::Limit));
                } else {
                    let id = opened.unwrap();
                    assert!(!op_ids.contains(&id));
                    op_ids.push(id);
                    model.ops.push((id, None));
                }
            }
            3 => {
                let Some(id) = random.pick(&op_ids) else {
                    continue;
                };
                let result = Completion {
                    status: Ok(()),
                    words: [step, 0],
                };
                let got = operations.complete(id, result);
                match model.ops.iter_mut().find(|(open, _)| *open == id) {
                    Some((_, state @ None)) => {
                        assert_eq!(got, Ok(WakeSet::of(id.process().slot())));
                        *state = Some(result);
                    }
                    _ => assert_eq!(got, Err(Error::Stale)),
                }
            }
            4 => {
                let Some(id) = random.pick(&op_ids) else {
                    continue;
                };
                let found = model.ops.iter().position(|(open, _)| *open == id);
                let cancel = random.below(2) == 0;
                let got = if cancel {
                    operations.cancel(id)
                } else {
                    operations.take(id)
                };
                match found {
                    Some(at) => {
                        let result = model.ops[at].1;
                        assert_eq!(got, Ok(result));
                        if cancel || result.is_some() {
                            model.ops.remove(at);
                        }
                    }
                    None => assert_eq!(got, Err(Error::Stale)),
                }
            }
            5 | 6 => {
                let period = if random.below(2) == 0 {
                    0
                } else {
                    1 + random.below(20)
                };
                let delay = if period == 0 {
                    random.below(50)
                } else {
                    period
                };
                let held = model
                    .timers
                    .iter()
                    .filter(|t| t.id.process() == process)
                    .count();
                let made = if period == 0 {
                    timers.once(process, Time(now), delay)
                } else {
                    timers.every(process, Time(now), period)
                };
                if !alive {
                    assert_eq!(made, Err(Error::Stale));
                } else if held == TIMERS {
                    assert_eq!(made, Err(Error::Limit));
                } else {
                    let id = made.unwrap();
                    assert!(!timer_ids.contains(&id));
                    timer_ids.push(id);
                    model.timers.push(ModelTimer {
                        id,
                        due: Some(now + delay),
                        period,
                        fired: None,
                    });
                }
            }
            7 => {
                let Some(id) = random.pick(&timer_ids) else {
                    continue;
                };
                let found = model.timers.iter().position(|t| t.id == id);
                let got = timers.cancel(id);
                match found {
                    Some(at) => {
                        assert_eq!(got, Ok(()));
                        model.timers.remove(at);
                    }
                    None => assert_eq!(got, Err(Error::Stale)),
                }
            }
            8 => {
                now += random.below(40);
                let mut wake = WakeSet::EMPTY;
                for timer in &mut model.timers {
                    let Some(mut due) = timer.due.filter(|due| *due <= now) else {
                        continue;
                    };
                    wake.insert(timer.id.process().slot());
                    timer.fired.get_or_insert(due);
                    if timer.period == 0 {
                        timer.due = None;
                    } else {
                        while due <= now {
                            due += timer.period;
                        }
                        timer.due = Some(due);
                    }
                }
                assert_eq!(timers.expire(Time(now)), wake);
            }
            9 => {
                let got = timers.take_fired(process);
                if !alive {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                }
                let oldest = model
                    .timers
                    .iter()
                    .filter(|t| t.id.process() == process)
                    .filter_map(|t| t.fired)
                    .min();
                let Some(id) = got.unwrap() else {
                    assert_eq!(oldest, None);
                    continue;
                };
                let at = model.timers.iter().position(|t| t.id == id).unwrap();
                assert_eq!(id.process(), process);
                assert_eq!(model.timers[at].fired, oldest);
                model.timers[at].fired = None;
                if model.timers[at].due.is_none() {
                    model.timers.remove(at);
                }
            }
            10 | 11 => {
                let event = Event { kind: 2, arg: step };
                let got = events.post(process, event);
                match model.events.iter_mut().find(|(p, ..)| *p == process) {
                    Some((_, queue, dropped)) if queue.len() == EVENTS => {
                        assert_eq!(got, Err(Error::Busy));
                        *dropped += 1;
                        assert_eq!(events.dropped(process), Ok(*dropped));
                    }
                    Some((_, queue, _)) => {
                        assert_eq!(got, Ok(WakeSet::of(process.slot())));
                        queue.push_back(event);
                    }
                    None => assert_eq!(got, Err(Error::Stale)),
                }
            }
            _ => {
                let got = events.take(process);
                match model.events.iter_mut().find(|(p, ..)| *p == process) {
                    Some((_, queue, _)) => assert_eq!(got, Ok(queue.pop_front())),
                    None => assert_eq!(got, Err(Error::Stale)),
                }
            }
        }
        let next = model.timers.iter().filter_map(|t| t.due).min();
        assert_eq!(timers.next_deadline(), next.map(Time));
    }
}
