// SPDX-License-Identifier: Apache-2.0
//! Host tests that drive the supervisor through a fake C dispatcher.

use std::collections::HashMap;
use std::sync::{Arc, Barrier, Mutex};
use std::vec::Vec;

use super::abi::{AbiError, RawAck, RawCommand};
use super::*;

const CLOCK: AppRef = AppRef(1);
const DASHBOARD: AppRef = AppRef(2);
const WEATHER: AppRef = AppRef(3);
const LAUNCHER: AppRef = AppRef(4);

const TICK: u16 = 1;
const COMPLETION: u16 = 2;

/// Stands in for the C adapter and both dispatch loops. It sees only raw
/// commands, tracks which instance each slot's VM context belongs to and
/// fails the test if the supervisor breaks the adapter contract.
#[derive(Default)]
struct FakeDispatcher {
    /// Instance whose execution context exists, from Launch until its stop
    /// acknowledgement.
    live: [Option<InstanceId>; 2],
    /// Command each slot is executing and has not acknowledged yet.
    executing: [Option<Command>; 2],
    /// Every event delivered, with the instance that received it.
    delivered: Vec<(InstanceId, Event)>,
    launches: Vec<InstanceId>,
    stops: Vec<InstanceId>,
    /// Outcomes by app for `start`, and by event kind for `on_event`.
    start_outcome: HashMap<AppRef, Outcome>,
    event_outcome: HashMap<u16, Outcome>,
    /// Every acknowledgement the supervisor accepted, for replay tests.
    acks: Vec<RawAck>,
}

impl FakeDispatcher {
    /// Takes the next command for `slot` and begins executing it.
    fn begin(&mut self, sup: &mut Supervisor, slot: Slot) -> Option<Command> {
        assert!(self.executing[slot as usize].is_none(), "{slot:?} is busy");
        let raw = RawCommand::from(sup.next_command(slot)?);
        let command = raw.decode().expect("supervisor sent a malformed command");
        let id = command.instance();
        assert_eq!(id.slot, slot, "command routed to the wrong dispatcher");
        match command {
            Command::Launch { .. } => {
                assert_eq!(
                    self.live[slot as usize], None,
                    "two live instances in {slot:?}"
                );
                if slot == Slot::Foreground {
                    // The adapter tears down an owned worker before its
                    // owner's replacement gets a context.
                    let worker_owner = sup.instance(Slot::Worker).and_then(|w| w.owner);
                    assert!(
                        worker_owner.is_none() || worker_owner == Some(id),
                        "foreground {id:?} launched while a worker owned by {worker_owner:?} remains"
                    );
                }
                self.live[slot as usize] = Some(id);
                self.launches.push(id);
            }
            Command::Event { event, .. } => {
                assert_eq!(
                    self.live[slot as usize],
                    Some(id),
                    "event for a dead instance"
                );
                self.delivered.push((id, event));
            }
            Command::Stop { .. } => {
                assert_eq!(
                    self.live[slot as usize],
                    Some(id),
                    "stop for a dead instance"
                );
            }
        }
        self.executing[slot as usize] = Some(command);
        Some(command)
    }

    /// Finishes the command `slot` is executing and acknowledges it.
    fn finish(&mut self, sup: &mut Supervisor, slot: Slot) {
        let command = self.executing[slot as usize]
            .take()
            .expect("nothing executing");
        let ack = match command {
            Command::Launch { instance, seq, app } => Ack::Launched {
                instance,
                seq,
                outcome: self
                    .start_outcome
                    .get(&app)
                    .copied()
                    .unwrap_or(Outcome::Continue),
            },
            Command::Event {
                instance,
                seq,
                event,
            } => Ack::Handled {
                instance,
                seq,
                outcome: self
                    .event_outcome
                    .get(&event.kind)
                    .copied()
                    .unwrap_or(Outcome::Continue),
            },
            Command::Stop { instance, seq } => {
                self.live[slot as usize] = None;
                self.stops.push(instance);
                Ack::Stopped { instance, seq }
            }
        };
        sup.acknowledge_raw(RawAck::from(ack))
            .expect("supervisor rejected a valid acknowledgement");
        self.acks.push(RawAck::from(ack));
    }

    /// Runs one command to completion on `slot`.
    fn step(&mut self, sup: &mut Supervisor, slot: Slot) -> Option<Command> {
        let command = self.begin(sup, slot)?;
        self.finish(sup, slot);
        Some(command)
    }

    /// Runs both dispatchers until neither has work. A slot whose callback a
    /// test is holding open with [`Self::begin`] is left alone.
    fn run(&mut self, sup: &mut Supervisor) {
        loop {
            let mut progressed = false;
            for slot in Slot::ALL {
                if self.executing[slot as usize].is_none() {
                    progressed |= self.step(sup, slot).is_some();
                }
            }
            if !progressed {
                return;
            }
        }
    }

    fn events_for(&self, id: InstanceId) -> Vec<Event> {
        self.delivered
            .iter()
            .filter(|(to, _)| *to == id)
            .map(|(_, event)| *event)
            .collect()
    }
}

fn notices(sup: &mut Supervisor) -> Vec<Notice> {
    std::iter::from_fn(|| sup.take_notice()).collect()
}

fn started(launch: ForegroundLaunch) -> InstanceId {
    match launch {
        ForegroundLaunch::Started(id) => id,
        ForegroundLaunch::Queued => panic!("launch was queued"),
    }
}

fn tick(arg: u32) -> Event {
    Event { kind: TICK, arg }
}

/// A foreground clock that has started and is between callbacks.
fn running_clock() -> (Supervisor, FakeDispatcher, InstanceId) {
    let mut sup = Supervisor::new();
    let mut fake = FakeDispatcher::default();
    let clock = started(sup.launch_foreground(CLOCK));
    fake.run(&mut sup);
    assert_eq!(notices(&mut sup), [Notice::Started(clock)]);
    (sup, fake, clock)
}

#[test]
fn second_spawn_is_busy_while_first_is_launching() {
    let (mut sup, mut fake, clock) = running_clock();
    let owned = sup
        .spawn_worker(Requester::Instance(clock), WEATHER)
        .unwrap();
    // The worker's start callback is still running on core 1.
    assert!(matches!(
        fake.begin(&mut sup, Slot::Worker),
        Some(Command::Launch { .. })
    ));
    assert_eq!(
        sup.spawn_worker(Requester::System, WEATHER),
        Err(SpawnError::Busy)
    );
    assert_eq!(
        sup.spawn_worker(Requester::Instance(clock), DASHBOARD),
        Err(SpawnError::Busy)
    );
    fake.finish(&mut sup, Slot::Worker);
    assert_eq!(
        sup.spawn_worker(Requester::System, WEATHER),
        Err(SpawnError::Busy)
    );
    let info = sup.instance(Slot::Worker).unwrap();
    assert_eq!(
        (info.id, info.owner, info.phase),
        (owned, Some(clock), Phase::Running)
    );
    assert_eq!(fake.launches.len(), 2);
}

#[test]
fn concurrent_spawns_reserve_exactly_one_worker() {
    for round in 0..200 {
        let (sup, _, clock) = running_clock();
        let sup = Arc::new(Mutex::new(sup));
        let gate = Arc::new(Barrier::new(2));
        let racers = [Requester::System, Requester::Instance(clock)].map(|requester| {
            let (sup, gate) = (Arc::clone(&sup), Arc::clone(&gate));
            std::thread::spawn(move || {
                gate.wait();
                let result = sup.lock().unwrap().spawn_worker(requester, WEATHER);
                (requester, result)
            })
        });
        let results = racers.map(|racer| racer.join().unwrap());
        let winners: Vec<_> = results.iter().filter(|(_, r)| r.is_ok()).collect();
        assert_eq!(winners.len(), 1, "round {round}: {results:?}");
        assert!(results.iter().any(|(_, r)| *r == Err(SpawnError::Busy)));

        let (winner, id) = (winners[0].0, winners[0].1.unwrap());
        let info = sup.lock().unwrap().instance(Slot::Worker).unwrap();
        assert_eq!(info.id, id);
        let expected_owner = match winner {
            Requester::System => None,
            Requester::Instance(owner) => Some(owner),
        };
        assert_eq!(info.owner, expected_owner);
    }
}

#[test]
fn spawn_requires_a_live_foreground_requester() {
    let (mut sup, mut fake, clock) = running_clock();
    let worker = sup.spawn_worker(Requester::System, WEATHER).unwrap();
    fake.run(&mut sup);
    assert_eq!(
        sup.spawn_worker(Requester::Instance(worker), WEATHER),
        Err(SpawnError::Denied)
    );
    sup.stop(Requester::System, worker).unwrap();
    sup.stop(Requester::System, clock).unwrap();
    // The clock is stopping: it may no longer claim the slot.
    assert_eq!(
        sup.spawn_worker(Requester::Instance(clock), WEATHER),
        Err(SpawnError::Stale)
    );
    // The worker slot stays reserved until its stop is acknowledged.
    assert_eq!(
        sup.spawn_worker(Requester::System, WEATHER),
        Err(SpawnError::Busy)
    );
    fake.run(&mut sup);
    assert!(sup.spawn_worker(Requester::System, WEATHER).is_ok());
}

#[test]
fn nonowner_cannot_stop_worker() {
    let (mut sup, mut fake, clock) = running_clock();
    let independent = sup.spawn_worker(Requester::System, WEATHER).unwrap();
    fake.run(&mut sup);
    assert_eq!(notices(&mut sup), [Notice::Started(independent)]);

    assert_eq!(
        sup.stop(Requester::Instance(clock), independent),
        Err(StopError::Denied)
    );
    assert_eq!(
        sup.stop(Requester::Instance(independent), clock),
        Err(StopError::Denied)
    );
    assert!(sup.is_live(independent) && sup.is_live(clock));
    assert_eq!(sup.next_command(Slot::Worker), None);

    // The wearer may stop any worker.
    sup.stop(Requester::System, independent).unwrap();
    fake.run(&mut sup);
    assert_eq!(
        notices(&mut sup),
        [Notice::Stopped {
            instance: independent,
            reason: StopReason::Requested
        }]
    );

    // The owner may stop its own child.
    let owned = sup
        .spawn_worker(Requester::Instance(clock), WEATHER)
        .unwrap();
    fake.run(&mut sup);
    sup.stop(Requester::Instance(clock), owned).unwrap();
    fake.run(&mut sup);
    assert_eq!(
        notices(&mut sup),
        [
            Notice::Started(owned),
            Notice::Stopped {
                instance: owned,
                reason: StopReason::StoppedByOwner
            },
        ]
    );
}

#[test]
fn former_owner_has_no_rights_over_slot_reuse() {
    let (mut sup, mut fake, clock) = running_clock();
    let owned = sup
        .spawn_worker(Requester::Instance(clock), WEATHER)
        .unwrap();
    fake.run(&mut sup);
    sup.stop(Requester::System, owned).unwrap();
    fake.run(&mut sup);
    let replacement = sup.spawn_worker(Requester::System, WEATHER).unwrap();
    fake.run(&mut sup);

    assert_eq!(
        sup.stop(Requester::Instance(clock), owned),
        Err(StopError::Stale)
    );
    assert_eq!(
        sup.stop(Requester::Instance(clock), replacement),
        Err(StopError::Denied)
    );
    assert!(sup.is_live(replacement));
}

#[test]
fn owner_exit_stops_its_worker() {
    let (mut sup, mut fake, clock) = running_clock();
    fake.event_outcome.insert(TICK, Outcome::Exit);
    let owned = sup
        .spawn_worker(Requester::Instance(clock), WEATHER)
        .unwrap();
    fake.run(&mut sup);

    sup.post_event(clock, tick(0)).unwrap();
    // A queued worker event must not outlive the owner's exit.
    sup.post_event(
        owned,
        Event {
            kind: COMPLETION,
            arg: 9,
        },
    )
    .unwrap();
    fake.step(&mut sup, Slot::Foreground);
    let worker = sup.instance(Slot::Worker).unwrap();
    assert_eq!((worker.phase, worker.queued_events), (Phase::Stopping, 0));
    assert_eq!(
        sup.post_event(
            owned,
            Event {
                kind: COMPLETION,
                arg: 10
            }
        ),
        Err(PostError::Stopping)
    );
    fake.run(&mut sup);

    assert_eq!(fake.events_for(owned), []);
    assert_eq!(fake.stops.len(), 2);
    assert!(fake.stops.contains(&owned) && fake.stops.contains(&clock));
    let mut seen = notices(&mut sup);
    seen.sort_by_key(
        |n| matches!(n, Notice::Stopped { instance, .. } if instance.slot == Slot::Foreground),
    );
    assert_eq!(
        seen,
        [
            Notice::Started(owned),
            Notice::Stopped {
                instance: owned,
                reason: StopReason::OwnerStopped
            },
            Notice::Stopped {
                instance: clock,
                reason: StopReason::Exited
            },
        ]
    );
    assert_eq!(sup.instance(Slot::Worker), None);
    assert!(sup.spawn_worker(Requester::System, WEATHER).is_ok());
}

#[test]
fn owner_exception_and_replacement_stop_its_worker() {
    for replace in [false, true] {
        let (mut sup, mut fake, clock) = running_clock();
        fake.event_outcome.insert(TICK, Outcome::Raised(7));
        let owned = sup
            .spawn_worker(Requester::Instance(clock), WEATHER)
            .unwrap();
        fake.run(&mut sup);
        notices(&mut sup);

        let (reason, next) = if replace {
            assert_eq!(sup.launch_foreground(DASHBOARD), ForegroundLaunch::Queued);
            (StopReason::Replaced, DASHBOARD)
        } else {
            sup.post_event(clock, tick(0)).unwrap();
            (StopReason::Raised(7), CLOCK)
        };
        fake.run(&mut sup);
        assert!(fake.stops.contains(&owned));
        assert!(notices(&mut sup).contains(&Notice::Stopped {
            instance: clock,
            reason
        }));
        assert_eq!(sup.instance(Slot::Worker), None);
        if replace {
            let next_fg = sup.instance(Slot::Foreground).unwrap();
            assert_eq!((next_fg.app, next_fg.id.generation), (next, 2));
        }
    }
}

#[test]
fn independent_worker_survives_foreground_changes() {
    let (mut sup, mut fake, clock) = running_clock();
    fake.event_outcome.insert(TICK, Outcome::Raised(3));
    let worker = sup.spawn_worker(Requester::System, WEATHER).unwrap();
    fake.run(&mut sup);
    sup.post_event(
        worker,
        Event {
            kind: COMPLETION,
            arg: 1,
        },
    )
    .unwrap();
    fake.begin(&mut sup, Slot::Worker);

    sup.post_event(clock, tick(0)).unwrap();
    fake.step(&mut sup, Slot::Foreground);
    fake.run(&mut sup);
    let dashboard = started(sup.launch_foreground(DASHBOARD));
    fake.run(&mut sup);
    sup.launch_foreground(LAUNCHER);
    fake.run(&mut sup);

    // The worker's callback was running across both replacements.
    fake.finish(&mut sup, Slot::Worker);
    assert!(sup.is_live(worker));
    assert!(!fake.stops.contains(&worker));
    assert_eq!(fake.stops, [clock, dashboard]);
    sup.post_event(
        worker,
        Event {
            kind: COMPLETION,
            arg: 2,
        },
    )
    .unwrap();
    fake.run(&mut sup);
    assert_eq!(
        fake.events_for(worker),
        [
            Event {
                kind: COMPLETION,
                arg: 1
            },
            Event {
                kind: COMPLETION,
                arg: 2
            }
        ]
    );
}

#[test]
fn old_completion_is_not_delivered_after_slot_reuse() {
    let (mut sup, mut fake, _) = running_clock();
    let first = sup.spawn_worker(Requester::System, WEATHER).unwrap();
    fake.run(&mut sup);
    // Completion queued for the first worker, then the worker is stopped
    // before its dispatcher picks it up.
    sup.post_event(
        first,
        Event {
            kind: COMPLETION,
            arg: 41,
        },
    )
    .unwrap();
    sup.stop(Requester::System, first).unwrap();
    fake.run(&mut sup);

    let second = sup.spawn_worker(Requester::System, WEATHER).unwrap();
    assert_eq!(second.slot, first.slot);
    assert_ne!(second.generation, first.generation);
    fake.run(&mut sup);

    // The native service finishes the first worker's transfer late.
    assert_eq!(
        sup.post_event(
            first,
            Event {
                kind: COMPLETION,
                arg: 42
            }
        ),
        Err(PostError::Stale)
    );
    // A delayed or duplicated acknowledgement for the old generation is
    // rejected without touching the new occupant.
    for ack in [
        Ack::Handled {
            instance: first,
            seq: 1,
            outcome: Outcome::Exit,
        },
        Ack::Stopped {
            instance: first,
            seq: 1,
        },
    ] {
        assert_eq!(sup.acknowledge(ack), Err(AckError::Stale));
    }
    let replayed: Vec<RawAck> = fake
        .acks
        .iter()
        .copied()
        .filter(|raw| raw.slot == Slot::Worker as u8 && raw.generation == first.generation)
        .collect();
    assert_eq!(replayed.len(), 2, "first worker's launch and stop");
    for raw in replayed {
        assert_eq!(sup.acknowledge_raw(raw), Err(AckError::Stale));
    }
    fake.run(&mut sup);

    assert_eq!(fake.events_for(first), []);
    assert_eq!(fake.events_for(second), []);
    assert!(sup.is_live(second));
    sup.post_event(
        second,
        Event {
            kind: COMPLETION,
            arg: 1,
        },
    )
    .unwrap();
    fake.run(&mut sup);
    assert_eq!(
        fake.events_for(second),
        [Event {
            kind: COMPLETION,
            arg: 1
        }]
    );
}

#[test]
fn home_latches_during_callback_and_precedes_queued_events() {
    let (mut sup, mut fake, clock) = running_clock();
    sup.post_event(clock, tick(1)).unwrap();
    sup.post_event(clock, tick(2)).unwrap();
    fake.begin(&mut sup, Slot::Foreground);

    // Pressed and released while tick 1 runs.
    sup.press_home();
    sup.press_home();
    assert_eq!(sup.take_home(), None);
    for arg in 3..=EVENT_QUEUE_DEPTH as u32 + 1 {
        sup.post_event(clock, tick(arg)).unwrap();
    }
    // Saturating the queue cannot discard the latched press.
    assert_eq!(sup.post_event(clock, tick(99)), Err(PostError::Full));

    fake.finish(&mut sup, Slot::Foreground);
    assert_eq!(
        sup.take_home(),
        Some(HomeRequest {
            foreground: Some(clock)
        })
    );
    assert_eq!(sup.take_home(), None);
    assert_eq!(sup.instance(Slot::Foreground).unwrap().phase, Phase::Held);
    assert_eq!(fake.step(&mut sup, Slot::Foreground), None);
    assert_eq!(fake.events_for(clock), [tick(1)]);

    // Pause-on-Home: resuming delivers the held events in order.
    assert!(sup.resume_foreground());
    fake.run(&mut sup);
    let expected: Vec<_> = (1..=EVENT_QUEUE_DEPTH as u32 + 1).map(tick).collect();
    assert_eq!(fake.events_for(clock), expected);
}

#[test]
fn stop_on_home_replaces_held_foreground() {
    let (mut sup, mut fake, clock) = running_clock();
    sup.post_event(clock, tick(1)).unwrap();
    sup.press_home();
    assert_eq!(
        sup.take_home(),
        Some(HomeRequest {
            foreground: Some(clock)
        })
    );
    assert_eq!(sup.launch_foreground(LAUNCHER), ForegroundLaunch::Queued);
    fake.run(&mut sup);
    assert_eq!(fake.events_for(clock), []);
    let launcher = sup.instance(Slot::Foreground).unwrap();
    assert_eq!((launcher.app, launcher.phase), (LAUNCHER, Phase::Running));
}

#[test]
fn home_waits_for_start_callback_and_works_without_foreground() {
    let mut sup = Supervisor::new();
    let mut fake = FakeDispatcher::default();
    sup.press_home();
    assert_eq!(sup.take_home(), Some(HomeRequest { foreground: None }));

    let clock = started(sup.launch_foreground(CLOCK));
    fake.begin(&mut sup, Slot::Foreground);
    sup.press_home();
    assert_eq!(sup.take_home(), None);
    fake.finish(&mut sup, Slot::Foreground);
    assert_eq!(
        sup.take_home(),
        Some(HomeRequest {
            foreground: Some(clock)
        })
    );
}

#[test]
fn acknowledgements_must_answer_the_outstanding_command() {
    let mut sup = Supervisor::new();
    let clock = started(sup.launch_foreground(CLOCK));
    assert_eq!(
        sup.acknowledge(Ack::Launched {
            instance: clock,
            seq: 1,
            outcome: Outcome::Continue
        }),
        Err(AckError::Unexpected),
        "ack before the command was issued"
    );
    let launch = sup.next_command(Slot::Foreground).unwrap();
    assert!(matches!(launch, Command::Launch { .. }));
    let seq = launch.seq();
    assert_ne!(seq, 0);
    // One command per slot at a time.
    sup.post_event(clock, tick(1)).unwrap();
    assert_eq!(sup.next_command(Slot::Foreground), None);
    for wrong in [
        Ack::Handled {
            instance: clock,
            seq,
            outcome: Outcome::Continue,
        },
        Ack::Stopped {
            instance: clock,
            seq,
        },
        Ack::Launched {
            instance: clock,
            seq: seq + 1,
            outcome: Outcome::Continue,
        },
    ] {
        assert_eq!(sup.acknowledge(wrong), Err(AckError::Unexpected));
    }
    let other_generation = InstanceId {
        generation: clock.generation + 1,
        ..clock
    };
    assert_eq!(
        sup.acknowledge(Ack::Launched {
            instance: other_generation,
            seq,
            outcome: Outcome::Continue
        }),
        Err(AckError::Stale)
    );
    let launched = Ack::Launched {
        instance: clock,
        seq,
        outcome: Outcome::Continue,
    };
    assert_eq!(sup.acknowledge(launched), Ok(()));
    assert_eq!(
        sup.acknowledge(launched),
        Err(AckError::Unexpected),
        "duplicate"
    );

    let event = sup.next_command(Slot::Foreground).unwrap();
    assert!(matches!(event, Command::Event { .. }));
    assert_ne!(event.seq(), seq);
    // A stop requested mid-callback waits for the callback to return.
    sup.stop(Requester::System, clock).unwrap();
    assert_eq!(sup.next_command(Slot::Foreground), None);
    assert_eq!(
        sup.acknowledge(Ack::Stopped {
            instance: clock,
            seq: event.seq()
        }),
        Err(AckError::Unexpected)
    );
    sup.acknowledge(Ack::Handled {
        instance: clock,
        seq: event.seq(),
        outcome: Outcome::Continue,
    })
    .unwrap();
    let stop = sup.next_command(Slot::Foreground).unwrap();
    assert!(matches!(stop, Command::Stop { instance, .. } if instance == clock));
    let stopped = Ack::Stopped {
        instance: clock,
        seq: stop.seq(),
    };
    sup.acknowledge(stopped).unwrap();
    assert_eq!(sup.instance(Slot::Foreground), None);
    assert_eq!(sup.acknowledge(stopped), Err(AckError::Stale));
}

/// Review finding: after event A is acknowledged and event B is dispatched to
/// the same instance, a replay of A's acknowledgement must not complete B.
#[test]
fn replayed_ack_does_not_complete_a_later_command() {
    let (mut sup, mut fake, clock) = running_clock();
    let launch_ack = *fake.acks.last().unwrap();
    sup.post_event(clock, tick(1)).unwrap();
    sup.post_event(clock, tick(2)).unwrap();
    fake.step(&mut sup, Slot::Foreground);
    let ack_a = *fake.acks.last().unwrap();
    let b = fake.begin(&mut sup, Slot::Foreground).unwrap();
    assert!(matches!(b, Command::Event { event, .. } if event == tick(2)));
    assert_ne!(b.seq(), ack_a.seq);

    sup.press_home();
    // A's ack names the same instance and command kind as B but not B's seq.
    assert_eq!(sup.acknowledge_raw(ack_a), Err(AckError::Unexpected));
    assert_eq!(sup.acknowledge_raw(launch_ack), Err(AckError::Unexpected));
    assert_eq!(
        sup.acknowledge_raw(RawAck {
            status: abi::STATUS_EXIT,
            ..ack_a
        }),
        Err(AckError::Unexpected)
    );

    // B stays outstanding and Home stays latched behind it.
    assert_eq!(sup.take_home(), None);
    assert_eq!(sup.next_command(Slot::Foreground), None);
    assert!(sup.is_live(clock));
    assert_eq!(
        sup.instance(Slot::Foreground).unwrap().phase,
        Phase::Running
    );

    fake.finish(&mut sup, Slot::Foreground);
    assert_eq!(
        sup.take_home(),
        Some(HomeRequest {
            foreground: Some(clock)
        })
    );
    assert_eq!(fake.events_for(clock), [tick(1), tick(2)]);
    // Neither replay is accepted afterwards either.
    assert_eq!(sup.acknowledge_raw(ack_a), Err(AckError::Unexpected));
}

#[test]
fn malformed_raw_acknowledgements_are_rejected() {
    let mut sup = Supervisor::new();
    let clock = started(sup.launch_foreground(CLOCK));
    let seq = sup.next_command(Slot::Foreground).unwrap().seq();
    let good = RawAck::from(Ack::Launched {
        instance: clock,
        seq,
        outcome: Outcome::Continue,
    });
    let cases = [
        (RawAck { kind: 9, ..good }, AbiError::Kind(9)),
        (RawAck { slot: 2, ..good }, AbiError::Slot(2)),
        (RawAck { status: 5, ..good }, AbiError::Status(5)),
        (
            RawAck {
                generation: 0,
                ..good
            },
            AbiError::Generation,
        ),
        (RawAck { seq: 0, ..good }, AbiError::Seq),
        (
            RawAck {
                reserved: 1,
                ..good
            },
            AbiError::Reserved,
        ),
        (RawAck { detail: 1, ..good }, AbiError::Reserved),
        (
            RawAck {
                kind: abi::COMMAND_STOP,
                status: abi::STATUS_EXIT,
                ..good
            },
            AbiError::Status(abi::STATUS_EXIT),
        ),
    ];
    for (raw, error) in cases {
        assert_eq!(sup.acknowledge_raw(raw), Err(AckError::Malformed(error)));
    }
    assert_eq!(
        sup.acknowledge_raw(RawAck {
            seq: seq + 1,
            ..good
        }),
        Err(AckError::Unexpected)
    );
    assert_eq!(sup.acknowledge_raw(good), Ok(()));
}

#[test]
fn command_layout_round_trips() {
    let instance = InstanceId {
        slot: Slot::Worker,
        generation: 0xdead_beef,
    };
    let commands = [
        Command::Launch {
            instance,
            seq: 1,
            app: WEATHER,
        },
        Command::Event {
            instance,
            seq: 0x0bad_cafe,
            event: Event {
                kind: 0xabcd,
                arg: 0x1234_5678,
            },
        },
        Command::Stop {
            instance,
            seq: u32::MAX,
        },
    ];
    for command in commands {
        assert_eq!(RawCommand::from(command).decode(), Ok(command));
    }
    assert_eq!(
        RawCommand::from(commands[1]),
        RawCommand {
            kind: abi::COMMAND_EVENT,
            slot: 1,
            event_kind: 0xabcd,
            generation: 0xdead_beef,
            seq: 0x0bad_cafe,
            arg: 0x1234_5678
        }
    );
    assert_eq!(
        RawCommand {
            seq: 0,
            ..RawCommand::from(commands[1])
        }
        .decode(),
        Err(AbiError::Seq)
    );
    for outcome in [Outcome::Continue, Outcome::Exit, Outcome::Raised(77)] {
        let ack = Ack::Handled {
            instance,
            seq: 0x0bad_cafe,
            outcome,
        };
        assert_eq!(RawAck::from(ack).decode(), Ok(ack));
    }
    assert_eq!(
        RawAck::from(Ack::Stopped { instance, seq: 7 }),
        RawAck {
            kind: abi::COMMAND_STOP,
            slot: 1,
            status: abi::STATUS_CONTINUE,
            reserved: 0,
            generation: 0xdead_beef,
            seq: 7,
            detail: 0
        }
    );
}

#[test]
fn command_seq_is_unique_per_slot_and_skips_zero() {
    let (mut sup, mut fake, clock) = running_clock();
    for arg in 0..3 {
        sup.post_event(clock, tick(arg)).unwrap();
    }
    fake.run(&mut sup);
    let seqs: Vec<u32> = fake.acks.iter().map(|raw| raw.seq).collect();
    assert_eq!(seqs, [1, 2, 3, 4]);

    sup.slots[Slot::Foreground as usize].seq = u32::MAX;
    sup.post_event(clock, tick(9)).unwrap();
    assert_eq!(fake.begin(&mut sup, Slot::Foreground).unwrap().seq(), 1);
    fake.finish(&mut sup, Slot::Foreground);
}

/// Review finding: when a foreground instance with an owned worker is
/// replaced, its replacement must not launch until both the owner and the
/// worker have acknowledged their stops, whichever acknowledgement comes first.
#[test]
fn replacement_waits_for_owned_worker_stop_in_either_order() {
    for worker_first in [false, true] {
        let (mut sup, mut fake, clock) = running_clock();
        let owned = sup
            .spawn_worker(Requester::Instance(clock), WEATHER)
            .unwrap();
        fake.run(&mut sup);
        notices(&mut sup);

        assert_eq!(sup.launch_foreground(DASHBOARD), ForegroundLaunch::Queued);
        let (first, second) = if worker_first {
            (Slot::Worker, Slot::Foreground)
        } else {
            (Slot::Foreground, Slot::Worker)
        };
        assert!(matches!(
            fake.step(&mut sup, first),
            Some(Command::Stop { .. })
        ));
        if worker_first {
            let info = sup.instance(Slot::Foreground).unwrap();
            assert_eq!((info.id, info.phase), (clock, Phase::Stopping));
        } else {
            // The next foreground poll must not launch the replacement.
            assert_eq!(sup.instance(Slot::Foreground), None);
            assert_eq!(fake.begin(&mut sup, Slot::Foreground), None);
            assert_eq!(sup.instance(Slot::Worker).unwrap().phase, Phase::Stopping);
        }
        assert_eq!(fake.launches.len(), 2, "worker_first={worker_first}");

        assert!(matches!(
            fake.step(&mut sup, second),
            Some(Command::Stop { .. })
        ));
        let next = sup.instance(Slot::Foreground).unwrap();
        assert_eq!((next.app, next.phase), (DASHBOARD, Phase::Starting));
        assert!(matches!(
            fake.step(&mut sup, Slot::Foreground),
            Some(Command::Launch { instance, .. }) if instance == next.id
        ));
        assert_eq!(fake.launches, [clock, owned, next.id]);
        let mut stops = fake.stops.clone();
        stops.sort_by_key(|id| id.slot as u8);
        assert_eq!(stops, [clock, owned]);
        let seen = notices(&mut sup);
        assert!(seen.contains(&Notice::Stopped {
            instance: owned,
            reason: StopReason::OwnerStopped
        }));
        assert!(seen.contains(&Notice::Stopped {
            instance: clock,
            reason: StopReason::Replaced
        }));
        assert_eq!(seen.last(), Some(&Notice::Started(next.id)));
    }
}

/// Every way an owner can leave the foreground slot before its worker's stop
/// is acknowledged: the next foreground launch is queued until the worker's
/// stop acknowledgement.
#[test]
fn foreground_launch_waits_for_stopping_owned_worker_on_every_path() {
    #[derive(Clone, Copy, Debug)]
    enum Exit {
        SystemStop,
        SelfStop,
        EventExit,
        EventRaise,
        StartRaise,
    }
    for path in [
        Exit::SystemStop,
        Exit::SelfStop,
        Exit::EventExit,
        Exit::EventRaise,
        Exit::StartRaise,
    ] {
        let mut sup = Supervisor::new();
        let mut fake = FakeDispatcher::default();
        fake.event_outcome.insert(TICK, Outcome::Exit);
        fake.event_outcome.insert(COMPLETION, Outcome::Raised(4));
        fake.start_outcome.insert(CLOCK, Outcome::Raised(6));
        let owner = started(sup.launch_foreground(CLOCK));
        let owned;
        if let Exit::StartRaise = path {
            // The worker is spawned from inside `start`, which then raises.
            fake.begin(&mut sup, Slot::Foreground);
            owned = sup
                .spawn_worker(Requester::Instance(owner), WEATHER)
                .unwrap();
            fake.step(&mut sup, Slot::Worker);
            fake.finish(&mut sup, Slot::Foreground);
        } else {
            fake.start_outcome.clear();
            fake.step(&mut sup, Slot::Foreground);
            owned = sup
                .spawn_worker(Requester::Instance(owner), WEATHER)
                .unwrap();
            fake.step(&mut sup, Slot::Worker);
            match path {
                Exit::SystemStop => sup.stop(Requester::System, owner).unwrap(),
                Exit::SelfStop => sup.stop(Requester::Instance(owner), owner).unwrap(),
                Exit::EventExit => sup.post_event(owner, tick(0)).unwrap(),
                Exit::EventRaise => sup
                    .post_event(
                        owner,
                        Event {
                            kind: COMPLETION,
                            arg: 0,
                        },
                    )
                    .unwrap(),
                Exit::StartRaise => unreachable!(),
            }
            if matches!(path, Exit::EventExit | Exit::EventRaise) {
                assert!(matches!(
                    fake.step(&mut sup, Slot::Foreground),
                    Some(Command::Event { .. })
                ));
            }
        }
        // The owner's stop is acknowledged first; the worker's is pending.
        assert!(matches!(
            fake.step(&mut sup, Slot::Foreground),
            Some(Command::Stop { .. })
        ));
        assert_eq!(sup.instance(Slot::Foreground), None, "{path:?}");
        assert_eq!(sup.instance(Slot::Worker).unwrap().phase, Phase::Stopping);

        assert_eq!(
            sup.launch_foreground(DASHBOARD),
            ForegroundLaunch::Queued,
            "{path:?}"
        );
        assert_eq!(sup.instance(Slot::Foreground), None);
        assert_eq!(fake.begin(&mut sup, Slot::Foreground), None);
        // A later request replaces the queued one.
        assert_eq!(sup.launch_foreground(LAUNCHER), ForegroundLaunch::Queued);
        // Home taken meanwhile reports no foreground and holds nothing.
        sup.press_home();
        assert_eq!(sup.take_home(), Some(HomeRequest { foreground: None }));

        assert!(matches!(
            fake.step(&mut sup, Slot::Worker),
            Some(Command::Stop { instance, .. }) if instance == owned
        ));
        let next = sup.instance(Slot::Foreground).unwrap();
        assert_eq!(next.app, LAUNCHER, "{path:?}");
        fake.run(&mut sup);
        assert_eq!(fake.launches, [owner, owned, next.id], "{path:?}");
        assert!(sup.is_live(next.id));
    }
}

/// An independent worker, running or stopping, never delays a foreground
/// launch.
#[test]
fn independent_worker_never_delays_foreground_launch() {
    let (mut sup, mut fake, clock) = running_clock();
    let worker = sup.spawn_worker(Requester::System, WEATHER).unwrap();
    fake.run(&mut sup);

    // Owner stop acknowledged while the independent worker runs a callback.
    sup.post_event(
        worker,
        Event {
            kind: COMPLETION,
            arg: 1,
        },
    )
    .unwrap();
    fake.begin(&mut sup, Slot::Worker);
    assert_eq!(sup.launch_foreground(DASHBOARD), ForegroundLaunch::Queued);
    fake.step(&mut sup, Slot::Foreground);
    let dashboard = sup.instance(Slot::Foreground).unwrap().id;
    assert!(matches!(
        fake.step(&mut sup, Slot::Foreground),
        Some(Command::Launch { .. })
    ));

    // The independent worker is stopping and the foreground is replaced.
    fake.finish(&mut sup, Slot::Worker);
    sup.stop(Requester::System, worker).unwrap();
    assert_eq!(sup.launch_foreground(LAUNCHER), ForegroundLaunch::Queued);
    fake.step(&mut sup, Slot::Foreground);
    let launcher = sup.instance(Slot::Foreground).unwrap().id;
    assert!(matches!(
        fake.step(&mut sup, Slot::Foreground),
        Some(Command::Launch { .. })
    ));
    assert_eq!(sup.instance(Slot::Worker).unwrap().phase, Phase::Stopping);

    // With the foreground slot empty, a launch starts at once.
    sup.stop(Requester::System, launcher).unwrap();
    fake.step(&mut sup, Slot::Foreground);
    let next = started(sup.launch_foreground(CLOCK));
    fake.run(&mut sup);
    assert_eq!(
        fake.launches,
        [clock, worker, dashboard, launcher, next],
        "independent worker stopped last"
    );
    assert_eq!(fake.stops.last(), Some(&worker));
}

#[test]
fn failed_worker_start_releases_slot() {
    let (mut sup, mut fake, clock) = running_clock();
    fake.start_outcome.insert(WEATHER, Outcome::Raised(5));
    let broken = sup.spawn_worker(Requester::System, WEATHER).unwrap();
    fake.run(&mut sup);
    assert_eq!(
        fake.stops,
        [broken],
        "the adapter tears down a failed start"
    );
    assert_eq!(
        notices(&mut sup),
        [Notice::Stopped {
            instance: broken,
            reason: StopReason::StartFailed(5)
        }]
    );
    assert!(sup.is_live(clock));
    fake.start_outcome.clear();
    let next = sup.spawn_worker(Requester::System, WEATHER).unwrap();
    fake.run(&mut sup);
    assert!(sup.is_live(next));
}

#[test]
fn stop_before_launch_releases_without_commands() {
    let (mut sup, mut fake, clock) = running_clock();
    let worker = sup
        .spawn_worker(Requester::Instance(clock), WEATHER)
        .unwrap();
    sup.stop(Requester::System, clock).unwrap();
    assert_eq!(sup.instance(Slot::Worker), None);
    assert_eq!(
        notices(&mut sup),
        [Notice::Stopped {
            instance: worker,
            reason: StopReason::OwnerStopped
        }]
    );
    fake.run(&mut sup);
    assert!(!fake.launches.contains(&worker));
    assert_eq!(fake.stops, [clock]);

    // Repeated replacements before the dispatcher runs keep only the last.
    assert!(matches!(
        sup.launch_foreground(DASHBOARD),
        ForegroundLaunch::Started(_)
    ));
    let last = started(sup.launch_foreground(LAUNCHER));
    fake.run(&mut sup);
    assert_eq!(fake.launches.last(), Some(&last));
    assert_eq!(sup.instance(Slot::Foreground).unwrap().app, LAUNCHER);
}

#[test]
fn generations_skip_zero_on_wraparound() {
    let mut sup = Supervisor::new();
    sup.slots[Slot::Worker as usize].generation = u32::MAX;
    let id = sup.spawn_worker(Requester::System, WEATHER).unwrap();
    assert_eq!(id.generation, 1);
}

#[test]
fn notice_overflow_is_counted() {
    let mut sup = Supervisor::new();
    for _ in 0..NOTICE_QUEUE_DEPTH + 3 {
        let id = sup.spawn_worker(Requester::System, WEATHER).unwrap();
        sup.stop(Requester::System, id).unwrap();
    }
    assert_eq!(sup.notices_dropped(), 3);
    assert_eq!(notices(&mut sup).len(), NOTICE_QUEUE_DEPTH);
}

/// Deterministic xorshift generator so failures reproduce.
struct Rng(u64);

impl Rng {
    fn below(&mut self, n: u64) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0 % n
    }
}

/// Random interleavings of requests, events, Home presses and slow
/// dispatchers. Each posted event carries its target's generation, so any
/// delivery to another generation is detected.
#[test]
fn random_interleavings_keep_invariants() {
    for seed in 1..=20u64 {
        let mut rng = Rng(seed.wrapping_mul(0x9e37_79b9_7f4a_7c15));
        let mut sup = Supervisor::new();
        let mut fake = FakeDispatcher::default();
        fake.event_outcome.insert(10, Outcome::Exit);
        fake.event_outcome.insert(11, Outcome::Raised(1));
        fake.start_outcome.insert(AppRef(9), Outcome::Raised(2));
        let mut known: Vec<InstanceId> = Vec::new();

        for _ in 0..5_000 {
            let slot = Slot::ALL[rng.below(2) as usize];
            match rng.below(13) {
                0 => {
                    if let ForegroundLaunch::Started(id) =
                        sup.launch_foreground(AppRef(rng.below(10) as u32))
                    {
                        known.push(id);
                    }
                }
                1 => {
                    let requester = match sup.instance(Slot::Foreground) {
                        Some(fg) if rng.below(2) == 0 => Requester::Instance(fg.id),
                        _ => Requester::System,
                    };
                    if let Ok(id) = sup.spawn_worker(requester, AppRef(rng.below(10) as u32)) {
                        known.push(id);
                    }
                }
                2 if !known.is_empty() => {
                    let target = known[rng.below(known.len() as u64) as usize];
                    let requester = match rng.below(3) {
                        0 => Requester::System,
                        _ => Requester::Instance(known[rng.below(known.len() as u64) as usize]),
                    };
                    let _ = sup.stop(requester, target);
                }
                3 | 4 | 5 if !known.is_empty() => {
                    let target = known[rng.below(known.len() as u64) as usize];
                    let kind = 1 + rng.below(12) as u16;
                    let _ = sup.post_event(
                        target,
                        Event {
                            kind,
                            arg: target.generation,
                        },
                    );
                }
                6 => sup.press_home(),
                7 => {
                    if sup.take_home().is_some() && rng.below(2) == 0 {
                        sup.resume_foreground();
                    }
                }
                12 if !fake.acks.is_empty() => {
                    // A replayed acknowledgement never applies twice.
                    let old = fake.acks[rng.below(fake.acks.len() as u64) as usize];
                    assert!(
                        sup.acknowledge_raw(old).is_err(),
                        "seed {seed}: replay accepted"
                    );
                }
                8 | 9 => {
                    if fake.executing[slot as usize].is_none() {
                        fake.begin(&mut sup, slot);
                    }
                }
                _ => {
                    if fake.executing[slot as usize].is_some() {
                        fake.finish(&mut sup, slot);
                    }
                }
            }
            // Queued foreground launches are reserved later; track them too.
            if let Some(fg) = sup.instance(Slot::Foreground) {
                if !known.contains(&fg.id) {
                    known.push(fg.id);
                }
            }
            check_invariants(&sup, &fake);
            while sup.take_notice().is_some() {}
        }
        for (to, event) in &fake.delivered {
            assert_eq!(
                event.arg, to.generation,
                "seed {seed}: cross-generation delivery"
            );
        }
        assert!(
            fake.launches.len() > 20 && fake.stops.len() > 20,
            "seed {seed} too idle"
        );
    }
}

fn check_invariants(sup: &Supervisor, fake: &FakeDispatcher) {
    for slot in Slot::ALL {
        let info = sup.instance(slot);
        // The dispatcher's live context is always the slot's occupant, so no
        // slot ever has two live instances.
        if let Some(live) = fake.live[slot as usize] {
            assert_eq!(
                info.map(|i| i.id),
                Some(live),
                "{slot:?} context outlived its slot"
            );
        }
        if let Some(command) = fake.executing[slot as usize] {
            assert_eq!(Some(command.instance()), info.map(|i| i.id));
        }
    }
    // A worker never outlives the foreground instance that owns it.
    if let Some(worker) = sup.instance(Slot::Worker) {
        if let (Some(owner), true) = (worker.owner, worker.phase != Phase::Stopping) {
            assert!(sup.is_live(owner), "owned worker outlived its owner");
        }
    }
}

/// U01 changes what an `AppRef` names only while no launch may still read
/// it. `launch_pending` must stay true from every launch request until that
/// launch's acknowledgement: reserved but not handed out, handed out but not
/// acknowledged, and queued behind a stopping foreground or owned worker.
#[test]
fn launch_pending_covers_every_unacknowledged_launch() {
    let mut sup = Supervisor::new();
    let mut fake = FakeDispatcher::default();
    assert!(!sup.launch_pending());

    // Reserved, then handed out, then acknowledged.
    let clock = started(sup.launch_foreground(CLOCK));
    assert!(sup.launch_pending());
    fake.begin(&mut sup, Slot::Foreground);
    assert!(sup.launch_pending());
    fake.finish(&mut sup, Slot::Foreground);
    assert!(!sup.launch_pending());

    // A worker launch, and one whose start raises: pending until its ack.
    let worker = sup.spawn_worker(Requester::System, WEATHER).unwrap();
    assert!(sup.launch_pending());
    fake.run(&mut sup);
    assert!(sup.is_live(worker) && !sup.launch_pending());
    sup.stop(Requester::System, worker).unwrap();
    assert!(
        !sup.launch_pending(),
        "a stop alone reads no registry entry"
    );
    fake.run(&mut sup);
    fake.start_outcome.insert(DASHBOARD, Outcome::Raised(6));
    sup.spawn_worker(Requester::System, DASHBOARD).unwrap();
    fake.begin(&mut sup, Slot::Worker);
    assert!(sup.launch_pending());
    fake.finish(&mut sup, Slot::Worker);
    assert!(!sup.launch_pending(), "a failed start has been read");
    fake.run(&mut sup);
    assert_eq!(sup.instance(Slot::Worker), None);
    fake.start_outcome.clear();

    // Replacement: queued while the old foreground and its owned worker stop.
    let owned = sup
        .spawn_worker(Requester::Instance(clock), WEATHER)
        .unwrap();
    fake.run(&mut sup);
    assert!(sup.is_live(owned) && !sup.launch_pending());
    sup.post_event(clock, tick(0)).unwrap();
    fake.begin(&mut sup, Slot::Foreground);
    assert_eq!(sup.launch_foreground(LAUNCHER), ForegroundLaunch::Queued);
    assert!(sup.launch_pending());
    fake.finish(&mut sup, Slot::Foreground);
    // Stop the foreground first; the owned worker still holds the queue.
    fake.step(&mut sup, Slot::Foreground);
    assert_eq!(sup.instance(Slot::Foreground), None);
    assert!(sup.launch_pending(), "queued behind the owned worker");
    fake.step(&mut sup, Slot::Worker);
    let next = sup.instance(Slot::Foreground).unwrap();
    assert_eq!(next.app, LAUNCHER);
    assert!(sup.launch_pending());
    fake.run(&mut sup);
    assert!(!sup.launch_pending());

    // A Home hold and a held foreground do not count.
    sup.press_home();
    assert!(sup.take_home().is_some());
    assert!(!sup.launch_pending());
    notices(&mut sup);
}

/// The native network images gate a registry entry on launches of that entry
/// only.
#[test]
fn launch_pending_for_one_reference_leaves_the_others_free() {
    let mut sup = Supervisor::new();
    let mut fake = FakeDispatcher::default();
    assert!(!sup.launch_pending_for(None));

    // A worker launch of app 2: reserved, handed out, acknowledged.
    sup.spawn_worker(Requester::System, DASHBOARD).unwrap();
    assert!(!sup.launch_pending_for(Some(CLOCK)));
    assert!(sup.launch_pending_for(Some(DASHBOARD)));
    assert!(sup.launch_pending_for(None));
    fake.begin(&mut sup, Slot::Worker);
    assert!(!sup.launch_pending_for(Some(CLOCK)));
    assert!(sup.launch_pending_for(Some(DASHBOARD)));
    fake.finish(&mut sup, Slot::Worker);
    assert!(!sup.launch_pending_for(Some(DASHBOARD)));
    assert!(!sup.launch_pending_for(None));

    // A foreground launch queued behind a busy one.
    let mut sup = Supervisor::new();
    let mut fake = FakeDispatcher::default();
    let clock = started(sup.launch_foreground(CLOCK));
    fake.run(&mut sup);
    sup.post_event(clock, tick(0)).unwrap();
    fake.begin(&mut sup, Slot::Foreground);
    assert_eq!(sup.launch_foreground(LAUNCHER), ForegroundLaunch::Queued);
    assert!(sup.launch_pending_for(Some(LAUNCHER)));
    assert!(!sup.launch_pending_for(Some(CLOCK)));
    assert!(!sup.launch_pending_for(Some(DASHBOARD)));
}
