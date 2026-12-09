// SPDX-License-Identifier: Apache-2.0
//! Host tests of the C-shaped supervisor operations. A fake adapter echoes
//! each command into its acknowledgement exactly as `zeniba_runtime.c` does.

use super::ops;
use super::*;
use crate::supervisor::abi::{
    COMMAND_EVENT, COMMAND_LAUNCH, COMMAND_STOP, STATUS_CONTINUE, STATUS_EXIT, STATUS_RAISED,
};

const FG: u8 = 0;
const WORKER: u8 = 1;
const TICK: u16 = 1;

/// Builds the acknowledgement the C adapter sends for `command`.
fn echo(command: RawCommand, status: u8, detail: u32) -> RawAck {
    RawAck {
        kind: command.kind,
        slot: command.slot,
        status,
        reserved: 0,
        generation: command.generation,
        seq: command.seq,
        detail,
    }
}

fn next(sup: &mut Supervisor, slot: u8) -> RawCommand {
    ops::next_command(sup, slot)
        .expect("valid slot")
        .expect("a command")
}

fn notices(sup: &mut Supervisor) -> Vec<RawNotice> {
    core::iter::from_fn(|| ops::take_notice(sup)).collect()
}

/// Runs the launch of the slot's occupant and returns its generation.
fn start(sup: &mut Supervisor, slot: u8) -> u32 {
    let launch = next(sup, slot);
    assert_eq!(launch.kind, COMMAND_LAUNCH);
    assert_eq!(ops::acknowledge(sup, echo(launch, STATUS_CONTINUE, 0)), OK);
    launch.generation
}

#[test]
fn layout_matches_the_c_header() {
    assert_eq!(core::mem::size_of::<RawNotice>(), 16);
    assert_eq!(core::mem::offset_of!(RawNotice, generation), 4);
    assert_eq!(core::mem::offset_of!(RawNotice, detail), 8);
    assert_eq!(core::mem::offset_of!(RawCommand, generation), 4);
    assert_eq!(core::mem::offset_of!(RawCommand, seq), 8);
    assert_eq!(core::mem::offset_of!(RawCommand, arg), 12);
    assert_eq!(core::mem::offset_of!(RawAck, status), 2);
    assert_eq!(core::mem::offset_of!(RawAck, seq), 8);
    assert_eq!(core::mem::offset_of!(RawAck, detail), 12);
}

#[test]
fn echoed_commands_drive_both_slots() {
    let mut sup = Supervisor::new();
    assert_eq!(ops::launch_foreground(&mut sup, 7), (OK, 1));
    assert_eq!(ops::spawn_worker(&mut sup, REQUESTER_SYSTEM, 0, 9), (OK, 1));

    let fg = next(&mut sup, FG);
    assert_eq!((fg.kind, fg.slot, fg.arg), (COMMAND_LAUNCH, FG, 7));
    let worker = next(&mut sup, WORKER);
    assert_eq!(
        (worker.kind, worker.slot, worker.arg),
        (COMMAND_LAUNCH, WORKER, 9)
    );
    // Both dispatchers run at once, so acknowledgements arrive in any order.
    assert_eq!(
        ops::acknowledge(&mut sup, echo(worker, STATUS_CONTINUE, 0)),
        OK
    );
    assert_eq!(ops::acknowledge(&mut sup, echo(fg, STATUS_CONTINUE, 0)), OK);
    let started: Vec<_> = notices(&mut sup).iter().map(|n| (n.kind, n.slot)).collect();
    assert_eq!(started, [(NOTICE_STARTED, WORKER), (NOTICE_STARTED, FG)]);

    assert_eq!(ops::post_event(&mut sup, WORKER, 1, TICK, 42), OK);
    let event = next(&mut sup, WORKER);
    assert_eq!(
        (event.kind, event.event_kind, event.arg),
        (COMMAND_EVENT, TICK, 42)
    );
    assert_ne!(event.seq, worker.seq);
    assert_eq!(
        ops::acknowledge(&mut sup, echo(event, STATUS_CONTINUE, 0)),
        OK
    );
    assert_eq!(ops::occupant(&sup, WORKER), 1);
}

#[test]
fn foreground_exception_leaves_the_worker_running() {
    let mut sup = Supervisor::new();
    ops::launch_foreground(&mut sup, 1);
    ops::spawn_worker(&mut sup, REQUESTER_SYSTEM, 0, 2);
    let fg = start(&mut sup, FG);
    let worker = start(&mut sup, WORKER);
    notices(&mut sup);

    ops::post_event(&mut sup, FG, fg, TICK, 1);
    ops::post_event(&mut sup, WORKER, worker, TICK, 1);
    let fg_event = next(&mut sup, FG);
    let worker_event = next(&mut sup, WORKER);
    let code = 0x0800_0011;
    assert_eq!(
        ops::acknowledge(&mut sup, echo(fg_event, STATUS_RAISED, code)),
        OK
    );
    // The worker's callback was running during the exception and completes.
    assert_eq!(
        ops::acknowledge(&mut sup, echo(worker_event, STATUS_CONTINUE, 0)),
        OK
    );
    let stop = next(&mut sup, FG);
    assert_eq!((stop.kind, stop.generation), (COMMAND_STOP, fg));
    assert_eq!(
        ops::acknowledge(&mut sup, echo(stop, STATUS_CONTINUE, 0)),
        OK
    );
    assert_eq!(
        notices(&mut sup),
        [RawNotice {
            kind: NOTICE_STOPPED,
            slot: FG,
            reason: REASON_RAISED,
            reserved: 0,
            generation: fg,
            detail: code,
            reserved2: 0,
        }]
    );

    // The worker keeps receiving work and a new foreground gets a new ID.
    assert_eq!(ops::post_event(&mut sup, WORKER, worker, TICK, 2), OK);
    assert_eq!(next(&mut sup, WORKER).arg, 2);
    assert_eq!(ops::launch_foreground(&mut sup, 1), (OK, fg + 1));
    assert_eq!(ops::post_event(&mut sup, FG, fg, TICK, 3), ERR_STALE);
}

#[test]
fn worker_start_failure_frees_the_slot() {
    let mut sup = Supervisor::new();
    ops::spawn_worker(&mut sup, REQUESTER_SYSTEM, 0, 3);
    let launch = next(&mut sup, WORKER);
    assert_eq!(
        ops::acknowledge(&mut sup, echo(launch, STATUS_RAISED, 5)),
        OK
    );
    let stop = next(&mut sup, WORKER);
    assert_eq!(
        ops::acknowledge(&mut sup, echo(stop, STATUS_CONTINUE, 0)),
        OK
    );
    let reasons: Vec<_> = notices(&mut sup)
        .iter()
        .map(|n| (n.reason, n.detail))
        .collect();
    assert_eq!(reasons, [(REASON_START_FAILED, 5)]);
    assert_eq!(ops::occupant(&sup, WORKER), 0);
    assert_eq!(ops::spawn_worker(&mut sup, REQUESTER_SYSTEM, 0, 3), (OK, 2));
}

#[test]
fn exit_status_stops_the_instance() {
    let mut sup = Supervisor::new();
    ops::launch_foreground(&mut sup, 1);
    let fg = start(&mut sup, FG);
    ops::post_event(&mut sup, FG, fg, TICK, 0);
    let event = next(&mut sup, FG);
    assert_eq!(ops::acknowledge(&mut sup, echo(event, STATUS_EXIT, 0)), OK);
    let stop = next(&mut sup, FG);
    assert_eq!(
        ops::acknowledge(&mut sup, echo(stop, STATUS_CONTINUE, 0)),
        OK
    );
    let last = notices(&mut sup).pop().unwrap();
    assert_eq!((last.kind, last.reason), (NOTICE_STOPPED, REASON_EXITED));
}

#[test]
fn acknowledgements_must_echo_the_command() {
    let mut sup = Supervisor::new();
    ops::launch_foreground(&mut sup, 1);
    let fg = start(&mut sup, FG);
    ops::post_event(&mut sup, FG, fg, TICK, 0);
    let event = next(&mut sup, FG);
    let good = echo(event, STATUS_CONTINUE, 0);

    let wrong_seq = RawAck {
        seq: event.seq + 1,
        ..good
    };
    assert_eq!(ops::acknowledge(&mut sup, wrong_seq), ERR_UNEXPECTED);
    assert_eq!(
        ops::acknowledge(&mut sup, RawAck { seq: 0, ..good }),
        ERR_MALFORMED
    );
    let wrong_kind = RawAck {
        kind: COMMAND_LAUNCH,
        ..good
    };
    assert_eq!(ops::acknowledge(&mut sup, wrong_kind), ERR_UNEXPECTED);
    let stale = RawAck {
        generation: fg + 1,
        ..good
    };
    assert_eq!(ops::acknowledge(&mut sup, stale), ERR_STALE);
    assert_eq!(
        ops::acknowledge(
            &mut sup,
            RawAck {
                reserved: 1,
                ..good
            }
        ),
        ERR_MALFORMED
    );
    assert_eq!(
        ops::acknowledge(&mut sup, RawAck { status: 9, ..good }),
        ERR_MALFORMED
    );
    // None of the rejected replies completed the event.
    assert_eq!(ops::acknowledge(&mut sup, good), OK);
    assert_eq!(ops::acknowledge(&mut sup, good), ERR_UNEXPECTED);
}

#[test]
fn requests_from_instances_and_bad_arguments() {
    let mut sup = Supervisor::new();
    ops::launch_foreground(&mut sup, 1);
    let fg = start(&mut sup, FG);

    // A foreground callback spawns an owned worker and may stop it.
    let (code, worker) = ops::spawn_worker(&mut sup, FG, fg, 2);
    assert_eq!(code, OK);
    assert_eq!(ops::spawn_worker(&mut sup, FG, fg, 2), (ERR_BUSY, 0));
    assert_eq!(
        ops::spawn_worker(&mut sup, WORKER, worker, 2),
        (ERR_DENIED, 0)
    );
    assert_eq!(ops::spawn_worker(&mut sup, FG, fg + 5, 2), (ERR_STALE, 0));
    assert_eq!(ops::stop(&mut sup, WORKER, worker, FG, fg), ERR_DENIED);
    assert_eq!(ops::stop(&mut sup, FG, fg, WORKER, worker), OK);

    assert_eq!(ops::spawn_worker(&mut sup, 2, 1, 2), (ERR_ARGUMENT, 0));
    assert_eq!(ops::spawn_worker(&mut sup, FG, 0, 2), (ERR_ARGUMENT, 0));
    assert_eq!(ops::stop(&mut sup, REQUESTER_SYSTEM, 0, 3, 1), ERR_ARGUMENT);
    assert_eq!(ops::post_event(&mut sup, FG, 0, TICK, 0), ERR_ARGUMENT);
    assert_eq!(ops::next_command(&mut sup, 2), Err(ERR_ARGUMENT));
    assert_eq!(ops::occupant(&sup, 9), 0);
}

#[test]
fn full_queue_and_stopping_target_are_reported() {
    let mut sup = Supervisor::new();
    ops::launch_foreground(&mut sup, 1);
    let fg = start(&mut sup, FG);
    for arg in 0..crate::supervisor::EVENT_QUEUE_DEPTH as u32 {
        assert_eq!(ops::post_event(&mut sup, FG, fg, TICK, arg), OK);
    }
    assert_eq!(ops::post_event(&mut sup, FG, fg, TICK, 99), ERR_FULL);
    assert_eq!(ops::stop(&mut sup, REQUESTER_SYSTEM, 0, FG, fg), OK);
    assert_eq!(ops::post_event(&mut sup, FG, fg, TICK, 99), ERR_STOPPING);
    assert_eq!(ops::launch_foreground(&mut sup, 1), (QUEUED, 0));
}

/// The adapter drains Stop handshakes before a KeyboardInterrupt leaves
/// `run()`. It finds them through `phase`: an interrupted owner and the
/// worker it owns both report `PHASE_STOPPING` until their dispatchers
/// answer the Stop, including while the worker's callback is still running.
#[test]
fn phase_tracks_stop_handshakes_of_an_owner_and_its_worker() {
    let mut sup = Supervisor::new();
    assert_eq!(ops::phase(&sup, FG), PHASE_FREE);
    assert_eq!(ops::phase(&sup, 2), ERR_ARGUMENT);
    ops::launch_foreground(&mut sup, 1);
    assert_eq!(ops::phase(&sup, FG), PHASE_STARTING);
    let fg = start(&mut sup, FG);
    assert_eq!(ops::phase(&sup, FG), PHASE_RUNNING);
    let (code, worker) = ops::spawn_worker(&mut sup, FG, fg, 2);
    assert_eq!(code, OK);
    assert_eq!(start(&mut sup, WORKER), worker);

    ops::post_event(&mut sup, FG, fg, TICK, 1);
    ops::post_event(&mut sup, WORKER, worker, TICK, 1);
    let fg_event = next(&mut sup, FG);
    let worker_event = next(&mut sup, WORKER);
    // Ctrl-C lands in the foreground callback while the worker is busy.
    let interrupted = (3 << 24) | 40;
    assert_eq!(
        ops::acknowledge(&mut sup, echo(fg_event, STATUS_RAISED, interrupted)),
        OK
    );
    assert_eq!(ops::phase(&sup, FG), PHASE_STOPPING);
    assert_eq!(ops::phase(&sup, WORKER), PHASE_STOPPING);
    // The worker's Stop waits for its running callback.
    assert_eq!(ops::next_command(&mut sup, WORKER), Ok(None));
    let fg_stop = next(&mut sup, FG);
    assert_eq!(fg_stop.kind, COMMAND_STOP);
    assert_eq!(
        ops::acknowledge(&mut sup, echo(fg_stop, STATUS_CONTINUE, 0)),
        OK
    );
    assert_eq!(ops::phase(&sup, FG), PHASE_FREE);
    assert_eq!(ops::phase(&sup, WORKER), PHASE_STOPPING);
    assert_eq!(
        ops::acknowledge(&mut sup, echo(worker_event, STATUS_CONTINUE, 0)),
        OK
    );
    let worker_stop = next(&mut sup, WORKER);
    assert_eq!(
        (worker_stop.kind, worker_stop.generation),
        (COMMAND_STOP, worker)
    );
    assert_eq!(ops::phase(&sup, WORKER), PHASE_STOPPING);
    assert_eq!(
        ops::acknowledge(&mut sup, echo(worker_stop, STATUS_CONTINUE, 0)),
        OK
    );
    assert_eq!(ops::phase(&sup, WORKER), PHASE_FREE);
    let stopped: Vec<_> = notices(&mut sup)
        .into_iter()
        .filter(|n| n.kind == NOTICE_STOPPED)
        .map(|n| (n.slot, n.generation, n.reason, n.detail))
        .collect();
    assert_eq!(
        stopped,
        [
            (FG, fg, REASON_RAISED, interrupted),
            (WORKER, worker, REASON_OWNER_STOPPED, 0)
        ]
    );
}

/// P08: Home pressed during a long foreground callback with a full event
/// queue takes effect only when the callback is acknowledged, holds the
/// foreground and is reported once. An independent worker keeps running.
#[test]
fn home_latched_during_a_long_callback_is_reported_once() {
    let mut sup = Supervisor::new();
    assert_eq!(ops::take_home(&mut sup), None);
    ops::launch_foreground(&mut sup, 1);
    let fg = start(&mut sup, FG);
    let (code, worker) = ops::spawn_worker(&mut sup, REQUESTER_SYSTEM, 0, 2);
    assert_eq!(code, OK);
    assert_eq!(start(&mut sup, WORKER), worker);
    for arg in 0..crate::supervisor::EVENT_QUEUE_DEPTH as u32 {
        assert_eq!(ops::post_event(&mut sup, FG, fg, TICK, arg), OK);
    }
    let long = next(&mut sup, FG);
    assert_eq!(long.kind, COMMAND_EVENT);
    ops::press_home(&mut sup);
    ops::press_home(&mut sup);
    // Not before the callback returns, and the queue stays full.
    assert_eq!(ops::take_home(&mut sup), None);
    assert_eq!(ops::post_event(&mut sup, FG, fg, TICK, 99), OK);
    assert_eq!(ops::post_event(&mut sup, FG, fg, TICK, 99), ERR_FULL);
    assert_eq!(
        ops::acknowledge(&mut sup, echo(long, STATUS_CONTINUE, 0)),
        OK
    );
    assert_eq!(ops::next_command(&mut sup, FG), Ok(None));
    assert_eq!(ops::take_home(&mut sup), Some(fg));
    assert_eq!(ops::take_home(&mut sup), None);
    assert_eq!(ops::phase(&sup, FG), PHASE_HELD);
    assert_eq!(ops::phase(&sup, WORKER), PHASE_RUNNING);
    // Stop on Home: the replacement waits only for the held foreground.
    assert_eq!(ops::launch_foreground(&mut sup, 3), (QUEUED, 0));
    let stop = next(&mut sup, FG);
    assert_eq!((stop.kind, stop.generation), (COMMAND_STOP, fg));
    assert_eq!(
        ops::acknowledge(&mut sup, echo(stop, STATUS_CONTINUE, 0)),
        OK
    );
    let replacement = start(&mut sup, FG);
    assert_ne!(replacement, fg);
    assert_eq!(ops::occupant(&sup, WORKER), worker);
    // Home with no foreground reports generation 0.
    assert_eq!(
        ops::stop(&mut sup, REQUESTER_SYSTEM, 0, FG, replacement),
        OK
    );
    let stop = next(&mut sup, FG);
    ops::acknowledge(&mut sup, echo(stop, STATUS_CONTINUE, 0));
    ops::press_home(&mut sup);
    assert_eq!(ops::take_home(&mut sup), Some(0));
}

/// S01: pause on Home through the C-shaped operation. The held foreground's
/// queued events run again after `resume_foreground`, and there is nothing to
/// resume once it has gone.
#[test]
fn resume_after_home_delivers_held_events() {
    let mut sup = Supervisor::new();
    assert!(!ops::resume_foreground(&mut sup));
    ops::launch_foreground(&mut sup, 1);
    let fg = start(&mut sup, FG);
    ops::press_home(&mut sup);
    assert_eq!(ops::take_home(&mut sup), Some(fg));
    assert_eq!(ops::post_event(&mut sup, FG, fg, TICK, 7), OK);
    assert_eq!(ops::next_command(&mut sup, FG), Ok(None));
    assert!(ops::resume_foreground(&mut sup));
    assert_eq!(ops::phase(&sup, FG), PHASE_RUNNING);
    let event = next(&mut sup, FG);
    assert_eq!((event.kind, event.arg), (COMMAND_EVENT, 7));
    assert_eq!(
        ops::acknowledge(&mut sup, echo(event, STATUS_CONTINUE, 0)),
        OK
    );
    assert_eq!(ops::stop(&mut sup, REQUESTER_SYSTEM, 0, FG, fg), OK);
    let stop = next(&mut sup, FG);
    ops::acknowledge(&mut sup, echo(stop, STATUS_CONTINUE, 0));
    assert!(!ops::resume_foreground(&mut sup));
}

/// U01 shell seams: `owner` and `queued` report the supervisor's instance
/// data for a process manager, and `resume_foreground` releases a Home hold
/// with the held events intact.
#[test]
fn owner_and_queued_report_instance_data() {
    let mut sup = Supervisor::new();
    assert_eq!((ops::owner(&sup, FG), ops::owner(&sup, WORKER)), (0, 0));
    assert_eq!((ops::queued(&sup, FG), ops::queued(&sup, WORKER)), (0, 0));
    assert_eq!(ops::owner(&sup, 2), 0);
    assert_eq!(ops::queued(&sup, 2), ERR_ARGUMENT);

    // An independent worker has no owner.
    let (code, independent) = ops::spawn_worker(&mut sup, REQUESTER_SYSTEM, 0, 2);
    assert_eq!(code, OK);
    assert_eq!(start(&mut sup, WORKER), independent);
    assert_eq!(ops::owner(&sup, WORKER), 0);
    assert_eq!(
        ops::stop(&mut sup, REQUESTER_SYSTEM, 0, WORKER, independent),
        OK
    );
    let stop = next(&mut sup, WORKER);
    ops::acknowledge(&mut sup, echo(stop, STATUS_CONTINUE, 0));

    // A worker spawned by the foreground names it, while it starts and runs.
    ops::launch_foreground(&mut sup, 1);
    let fg = start(&mut sup, FG);
    assert_eq!(ops::owner(&sup, FG), 0);
    let (code, owned) = ops::spawn_worker(&mut sup, FG, fg, 3);
    assert_eq!(code, OK);
    assert_eq!(ops::owner(&sup, WORKER), fg);
    assert_eq!(start(&mut sup, WORKER), owned);
    assert_eq!(ops::owner(&sup, WORKER), fg);

    // Held events wait in the queue and are counted until the resume.
    ops::press_home(&mut sup);
    assert_eq!(ops::take_home(&mut sup), Some(fg));
    for arg in 0..3 {
        assert_eq!(ops::post_event(&mut sup, FG, fg, TICK, arg), OK);
    }
    assert_eq!(ops::post_event(&mut sup, WORKER, owned, TICK, 9), OK);
    assert_eq!((ops::queued(&sup, FG), ops::queued(&sup, WORKER)), (3, 1));
    assert_eq!(ops::next_command(&mut sup, FG), Ok(None));
    assert!(ops::resume_foreground(&mut sup));
    let event = next(&mut sup, FG);
    assert_eq!((event.kind, event.arg), (COMMAND_EVENT, 0));
    assert_eq!(ops::queued(&sup, FG), 2);
    assert_eq!(
        ops::acknowledge(&mut sup, echo(event, STATUS_CONTINUE, 0)),
        OK
    );

    // The owner stops: its queued events are dropped and the worker
    // reports its owner until its own stop completes.
    let worker_event = next(&mut sup, WORKER);
    assert_eq!(ops::stop(&mut sup, REQUESTER_SYSTEM, 0, FG, fg), OK);
    assert_eq!(ops::queued(&sup, FG), 0);
    assert_eq!(ops::phase(&sup, WORKER), PHASE_STOPPING);
    assert_eq!(ops::owner(&sup, WORKER), fg);
    ops::acknowledge(&mut sup, echo(worker_event, STATUS_CONTINUE, 0));
    let fg_stop = next(&mut sup, FG);
    ops::acknowledge(&mut sup, echo(fg_stop, STATUS_CONTINUE, 0));
    let worker_stop = next(&mut sup, WORKER);
    assert_eq!(worker_stop.kind, COMMAND_STOP);
    ops::acknowledge(&mut sup, echo(worker_stop, STATUS_CONTINUE, 0));
    assert_eq!(
        (ops::owner(&sup, WORKER), ops::queued(&sup, WORKER)),
        (0, 0)
    );
    assert!(!ops::resume_foreground(&mut sup));
}
