# Supervisor and adapter contract

The Rust supervisor in [`firmware/src/supervisor`](../firmware/src/supervisor) decides process lifetimes for the foreground and worker slots. It holds no hardware, never allocates and never calls guest code. This page documents its rules and the messages it exchanges with the C runtime adapter. The [architecture](architecture.md#dispatch-and-teardown) gives the surrounding design.

The current firmware image still only blinks the rear LED. Task P04 connects the supervisor to the threaded MicroPython dispatch loops.

## Slots, instances and generations

There are two slots. `Foreground` is dispatched on core 0 and `Worker` on core 1. Every reservation of a slot issues the next 32-bit generation for that slot, skipping 0. An `InstanceId` is the pair of slot and generation, so an ID never matches the instance that later reuses its slot. Native services put the destination `InstanceId` and their own operation ID on every completion.

A slot holds at most one instance from reservation until its dispatcher acknowledges the stop. A reservation is a single call into the supervisor on core 0, so two spawn attempts cannot both succeed. The loser gets `Busy` and the current worker keeps running.

| Request | Allowed requester | Result |
| --- | --- | --- |
| `launch_foreground(app)` | System | Reserves the slot. If occupied, stops the occupant with reason `Replaced` and launches `app` after the stop completes. A later request replaces a queued one. |
| `spawn_worker(System, app)` | System | Starts an independent worker. `Busy` while the slot is reserved or stopping. |
| `spawn_worker(Instance(fg), app)` | The live foreground instance | Starts a worker owned by `fg`. Worker instances get `Denied` and stopping or replaced instances get `Stale`. |
| `stop(System, id)` | System | Stops any instance. |
| `stop(Instance(r), id)` | `r` is live and is `id` or owns `id` | Other requesters get `Denied`. An `id` that no longer occupies its slot gets `Stale`. |

Ownership belongs to the instance that spawned the worker, not to its package. When a foreground instance stops for any reason, the supervisor also stops the worker it owns with reason `OwnerStopped`. An independent worker survives foreground exits, exceptions and replacements.

## Messages

The supervisor sends a slot's dispatcher one command at a time and waits for exactly one acknowledgement before sending the next. Board code polls `next_command(slot)`, hands the result to that slot's dispatcher and passes the reply to `acknowledge` or `acknowledge_raw`. Every launched instance sees this sequence:

```text
Launch -> ack -> (Event -> ack)* -> Stop -> ack
```

`Stop` follows the `Launch` acknowledgement even if `start` raised, so the adapter can release a partially initialized context. An instance stopped before its `Launch` was polled is released without any command, because the adapter holds nothing for it. A stop requested during a callback waits until the callback is acknowledged. Stopping discards the instance's queued events and rejects new ones with `Stopping`.

The adapter reports how each callback returned. `Continue` keeps the instance running. `Exit` stops it with reason `Exited`. `Raised(code)` stops it with `StartFailed(code)` from `start` or `Raised(code)` from an event. The supervisor rejects an acknowledgement whose instance no longer occupies the slot (`Stale`) or that does not answer the outstanding command (`Unexpected`).

### C layout

[`abi.rs`](../firmware/src/supervisor/abi.rs) defines both structs. Each is 12 bytes with 4-byte alignment and contains only integers. Rust validates every field of an acknowledgement before acting on it.

```c
struct zeniba_command {      /* Rust to C */
    uint8_t  kind;           /* 1 launch, 2 event, 3 stop */
    uint8_t  slot;           /* 0 foreground, 1 worker */
    uint16_t event_kind;     /* event only, otherwise 0 */
    uint32_t generation;     /* never 0 */
    uint32_t arg;            /* launch: app reference, event: event argument, stop: 0 */
};

struct zeniba_ack {          /* C to Rust */
    uint8_t  kind;           /* kind of the command being answered */
    uint8_t  slot;
    uint8_t  status;         /* 0 continue, 1 exit, 2 raised; stop requires 0 */
    uint8_t  reserved;       /* 0 */
    uint32_t generation;
    uint32_t detail;         /* error code when raised, otherwise 0 */
};
```

The adapter must catch Python exceptions before returning to Rust. It must finish `Stop` by cancelling the instance's timers and transfers, unregistering its services and releasing its roots. A native completion that arrives after that point is posted with the old `InstanceId` and the supervisor rejects it with `Stale`. The service then releases the operation's resources.

## Home and notices

`press_home` sets a latch kept outside the event queues, so a full queue cannot discard it. The latch takes effect once the foreground has no command outstanding, which includes its `start` callback. `take_home` then returns the foreground instance, and that instance stops receiving events. Queued events stay in its queue. The shell either calls `resume_foreground` to deliver them in order (pause on Home) or replaces the app with `launch_foreground` (stop on Home). Repeated presses before the callback returns produce one request.

`take_notice` reports `Started` when `start` returns normally and `Stopped` with the first recorded reason when a slot becomes free. The notice queue holds eight entries. Further notices are dropped and counted by `notices_dropped`. Each instance queues at most eight events. `post_event` returns `Full` beyond that.

## Host tests

```sh
nix develop -c cargo test --manifest-path firmware/Cargo.toml
```

The tests drive the supervisor through a fake dispatcher that sees only the raw C structs. The fake fails the test if a slot ever holds two live contexts or receives an event or stop for an instance it does not hold. The tests cover these cases.

- Two spawn attempts, both during a pending launch and from two threads behind a barrier for 200 rounds. Exactly one reserves the worker.
- Stop rights for the wearer, the owner, a nonowner, a worker and a former owner after the slot is reused.
- Owner exit, exception and replacement stopping the owned worker, and an independent worker surviving all three.
- A completion and late acknowledgements for an old generation after slot reuse. The replacement receives nothing.
- Home pressed during a callback and during `start`, with a saturated queue, followed by pause and stop on Home.
- Acknowledgement ordering, duplicates and malformed raw acknowledgements.
- A failed worker start releasing its slot, and generation wraparound.
- 100,000 seeded random steps of requests, events, Home presses and slow dispatchers. Every delivered event carries its target generation, and no owned worker outlives its owner.

`nix flake check` does not run these tests yet. Wiring them into the flake belongs with the build integration in task P01.
