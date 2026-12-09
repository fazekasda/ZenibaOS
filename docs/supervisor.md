# Supervisor and adapter contract

The Rust supervisor in [`firmware/src/supervisor`](../firmware/src/supervisor) decides process lifetimes for the foreground and worker slots. It holds no hardware, never allocates and never calls guest code. This page documents its rules and the messages it exchanges with the C runtime adapter. The [architecture](architecture.md#dispatch-and-teardown) gives the surrounding design.

The default firmware image still only blinks the rear LED. The P04 experiment image runs the supervisor under threaded MicroPython through the C adapter in [`firmware/runtime`](../firmware/runtime). [Threaded VM and protected dispatch](threaded-vm.md) describes the dispatch loops and the C entry points (`zeniba_sv_*`) that carry these messages.

## Slots, instances and generations

There are two slots. `Foreground` is dispatched on core 0 and `Worker` on core 1. Every reservation of a slot issues the next 32-bit generation for that slot, skipping 0. An `InstanceId` is the pair of slot and generation, so an ID never matches the instance that later reuses its slot. Native services put the destination `InstanceId` and their own operation ID on every completion.

A slot holds at most one instance from reservation until its dispatcher acknowledges the stop. A reservation is a single call into the supervisor on core 0, so two spawn attempts cannot both succeed. The loser gets `Busy` and the current worker keeps running.

| Request | Allowed requester | Result |
| --- | --- | --- |
| `launch_foreground(app)` | System | Reserves the slot and returns `Started`. If occupied, stops the occupant with reason `Replaced` and returns `Queued`. A queued app is reserved after the old foreground and any worker it owned have both acknowledged their stops. A later request replaces a queued one. |
| `spawn_worker(System, app)` | System | Starts an independent worker. `Busy` while the slot is reserved or stopping. |
| `spawn_worker(Instance(fg), app)` | The live foreground instance | Starts a worker owned by `fg`. Worker instances get `Denied` and stopping or replaced instances get `Stale`. |
| `stop(System, id)` | System | Stops any instance. |
| `stop(Instance(r), id)` | `r` is live and is `id` or owns `id` | Other requesters get `Denied`. An `id` that no longer occupies its slot gets `Stale`. |

Ownership belongs to the instance that spawned the worker, not to its package. When a foreground instance stops for any reason, the supervisor also stops the worker it owns with reason `OwnerStopped`. An independent worker survives foreground exits, exceptions and replacements.

The two stop acknowledgements can arrive in either order. The next foreground app gets no reservation, and so no `Launch`, while the worker slot still holds a worker owned by an earlier foreground instance. This holds for replacement and for a `launch_foreground` issued after the owner has already left the slot through a stop, exit or exception. In that case the call returns `Queued` and the app is reserved by the worker's stop acknowledgement. A running or stopping independent worker never delays a foreground launch.

## Messages

The supervisor sends a slot's dispatcher one command at a time and waits for exactly one acknowledgement before sending the next. Each command carries a 32-bit `seq` that the slot issues fresh for every command, skipping 0. The acknowledgement repeats it. Board code polls `next_command(slot)`, hands the result to that slot's dispatcher and passes the reply to `acknowledge` or `acknowledge_raw`. Every launched instance sees this sequence:

```text
Launch -> ack -> (Event -> ack)* -> Stop -> ack
```

`Stop` follows the `Launch` acknowledgement even if `start` raised, so the adapter can release a partially initialized context. An instance stopped before its `Launch` was polled is released without any command, because the adapter holds nothing for it. A stop requested during a callback waits until the callback is acknowledged. Stopping discards the instance's queued events and rejects new ones with `Stopping`.

The adapter reports how each callback returned. `Continue` keeps the instance running. `Exit` stops it with reason `Exited`. `Raised(code)` stops it with `StartFailed(code)` from `start` or `Raised(code)` from an event. The supervisor rejects an acknowledgement whose instance no longer occupies the slot (`Stale`) or that does not answer the outstanding command by kind and `seq` (`Unexpected`). A rejected acknowledgement changes no state. Because `seq` differs between commands, a delayed or replayed acknowledgement of an earlier callback cannot complete the instance's current one, release a latched Home or unblock the next command. A `seq` repeats only after 2^32 commands on one slot.

### C layout

[`abi.rs`](../firmware/src/supervisor/abi.rs) defines both structs. Each is 16 bytes with 4-byte alignment and contains only integers. Rust validates every field of an acknowledgement before acting on it.

```c
struct zeniba_command {      /* Rust to C */
    uint8_t  kind;           /* 1 launch, 2 event, 3 stop */
    uint8_t  slot;           /* 0 foreground, 1 worker */
    uint16_t event_kind;     /* event only, otherwise 0 */
    uint32_t generation;     /* never 0 */
    uint32_t seq;            /* identifies this command, never 0 */
    uint32_t arg;            /* launch: app reference, event: event argument, stop: 0 */
};

struct zeniba_ack {          /* C to Rust */
    uint8_t  kind;           /* kind of the command being answered */
    uint8_t  slot;
    uint8_t  status;         /* 0 continue, 1 exit, 2 raised; stop requires 0 */
    uint8_t  reserved;       /* 0 */
    uint32_t generation;
    uint32_t seq;            /* seq of the command being answered */
    uint32_t detail;         /* error code when raised, otherwise 0 */
};
```

The adapter must catch Python exceptions before returning to Rust. It must finish `Stop` by cancelling the instance's timers and transfers, unregistering its services and releasing its roots. A native completion that arrives after that point is posted with the old `InstanceId` and the supervisor rejects it with `Stale`. The service then releases the operation's resources.

## Home and notices

`press_home` sets a latch kept outside the event queues, so a full queue cannot discard it. The latch takes effect once the foreground has no command outstanding, which includes its `start` callback. `take_home` then returns the foreground instance, and that instance stops receiving events. Queued events stay in its queue. The shell either calls `resume_foreground` to deliver them in order (pause on Home) or replaces the app with `launch_foreground` (stop on Home). Repeated presses before the callback returns produce one request.

The C adapter reaches the latch through `zeniba_sv_press_home()` and `zeniba_sv_take_home()`, which writes the held foreground's generation (0 if none was live) and returns 1 once the request has taken effect. System code calls them as `_zeniba.press_home()` and `_zeniba.take_home()` ([lifecycle gate](lifecycle-gate.md#home)). `zeniba_sv_resume_foreground()` clears the hold for pause on Home and returns 1 if a live foreground was resumed. System code calls it as `_zeniba.resume()`. `zeniba_sv_owner(slot)` and `zeniba_sv_queued(slot)` report the occupant's owning foreground and its count of queued events from `Supervisor::instance()`, as `_zeniba.owner()` and `_zeniba.queued()` ([launcher seams](launcher.md#runtime-bindings-for-the-seams)).

`take_notice` reports `Started` when `start` returns normally and `Stopped` with the first recorded reason when a slot becomes free. The notice queue holds eight entries. Further notices are dropped and counted by `notices_dropped`. Each instance queues at most eight events. `post_event` returns `Full` beyond that.

## Host tests

```sh
nix develop -c cargo test --manifest-path firmware/Cargo.toml
```

`nix flake check` runs the same suite in the `supervisor-tests` check, a native build separate from the firmware package. CI runs `nix flake check`.

The tests drive the supervisor through a fake dispatcher that sees only the raw C structs. The fake fails the test if a slot ever holds two live contexts, receives an event or stop for an instance it does not hold, or launches a foreground instance while a worker owned by another foreground instance remains. The tests cover these cases.

- Two spawn attempts, both during a pending launch and from two threads behind a barrier for 200 rounds. Exactly one reserves the worker.
- Stop rights for the wearer, the owner, a nonowner, a worker and a former owner after the slot is reused.
- Owner exit, exception and replacement stopping the owned worker, and an independent worker surviving all three.
- A completion and late acknowledgements for an old generation after slot reuse. The replacement receives nothing.
- Home pressed during a callback and during `start`, with a saturated queue, followed by pause and stop on Home.
- Acknowledgement ordering, duplicates and malformed raw acknowledgements, including `seq` 0.
- A replay of event A's acknowledgement while event B of the same instance runs with Home latched. It is rejected, B stays outstanding and Home waits for B.
- Foreground replacement with an owned worker, with the owner's and the worker's stop acknowledged in both orders. The replacement launches after both.
- A foreground launch after the owner left through a system stop, self stop, exit, event exception or `start` exception, while its worker is still stopping. An independent worker, running or stopping, delays none of them.
- A failed worker start releasing its slot, and generation wraparound.
- 100,000 seeded random steps of requests, events, Home presses, slow dispatchers and replayed acknowledgements. Every delivered event carries its target generation, no owned worker outlives its owner and no replayed acknowledgement is accepted.
