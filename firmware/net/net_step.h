// SPDX-License-Identifier: Apache-2.0
//
// The core 0 network driver step (task N15). Internal to the native network
// C code: no Rust record mirrors it and it is not part of the ABI in
// net_abi.h.
//
// Core 0 calls zn_step_run where Shell.poll_network runs today. One call:
//
//   1. Takes closes from the command queue (N11) and releases each one at
//      once through engine.close, before anything else for that index runs.
//      If a schedule pass is open, the index is also ended in it, so the
//      rest of the pass gives it no deadline check and no turn.
//   2. Snapshots the port completion slots under the port lock, clears
//      them, releases the lock and only then hands each one to
//      engine.completion.
//   3. Takes the remaining queue items: commands go to engine.command and
//      are freed with zn_queue_done; STOPPED goes to engine.stopped once.
//   4. Runs schedule work until the pass ends or the time budget is used.
//      A pass that ran out of time continues in the next call with
//      schedule.next, never schedule.begin, which would drop the rest of
//      the pass (N10). A new pass begins only after next gave no work.
//
// Policy. The order of cancellations, deadline checks and turns, the turn
// rotation and the handshake permission all belong to the schedule hooks,
// which the binding maps to the Rust Schedule of N10. This file adds no
// ordering of its own beyond the step phases above.
//
// Locks and reentry.
//
// - Port callbacks (lwIP, PendSV, either core) run with the port lock held.
//   They call only zn_step_port_signal, which writes a fixed slot. It
//   allocates nothing and calls no hook.
// - Every engine and schedule hook runs with neither the port lock nor the
//   queue lock held. The driver takes the port lock only around the slot
//   snapshot and the queue lock only inside zn_queue_* calls, and never
//   holds both.
// - A hook may enter the port; the port may then complete synchronously and
//   call zn_step_port_signal on this core. That completion is delivered in
//   the next call. A hook may submit to the queue. A hook that calls
//   zn_step_run again gets ZN_STATUS_BUSY and changes nothing.
//
// Guest notification is not done here. The watch seam of N12 is separate;
// an engine that wants to wake an owner does so from its own hooks.
#ifndef ZENIBA_NET_STEP_H
#define ZENIBA_NET_STEP_H

#include <stdint.h>

#include "net_abi.h"
#include "queue.h"

// Resource indices the driver serves, the same as the queue's.
#define ZN_STEP_INDICES ZN_QUEUE_INDICES
// Most queue items one call takes: every descriptor, every close and STOPPED.
#define ZN_STEP_MAX_ITEMS (ZN_QUEUE_DEPTH + ZN_QUEUE_INDICES + 1u)
// Most schedule work one call runs: one full pass of the N10 bound 2 * N.
#define ZN_STEP_MAX_WORK (2u * ZN_STEP_INDICES)

// What the engine found before a pass. Bit i stands for index i. The N10
// Ready record.
typedef struct {
    uint32_t cancelled;
    uint32_t active;
    uint32_t handshake;
} zn_step_ready_t;

typedef enum {
    ZN_STEP_WORK_CANCEL = 1,
    ZN_STEP_WORK_DEADLINE = 2,
    ZN_STEP_WORK_TURN = 3,
} zn_step_work_kind_t;

// The N10 Work value.
typedef struct {
    uint8_t kind;      // zn_step_work_kind_t
    uint8_t handshake; // turn only
    uint16_t index;
} zn_step_work_t;

typedef struct {
    // The N10 Schedule: begin a pass, give the next work (nonzero) or end
    // it (zero), take an ended index out of the rest of the pass.
    void (*begin)(void *ctx, const zn_step_ready_t *ready);
    int (*next)(void *ctx, zn_step_work_t *work);
    void (*end)(void *ctx, uint16_t index);
} zn_step_schedule_ops_t;

typedef struct {
    void (*ready)(void *ctx, zn_step_ready_t *ready);
    // The queue retired this identity: release the resource now.
    void (*close)(void *ctx, const zn_identity_t *identity);
    // Port events for an index. generation is the port's value at the latest
    // signal; the engine drops a stale one. count is the number of signals
    // merged into flags.
    void (*completion)(void *ctx, uint16_t index, uint32_t generation, uint32_t flags,
                       uint32_t count);
    // A published command. Its bytes stay valid only during the call.
    void (*command)(void *ctx, const zn_queue_item_t *item);
    void (*stopped)(void *ctx);
    // Schedule work.
    void (*cancel)(void *ctx, uint16_t index);
    // Nonzero when the resource ended; the driver then ends it in the pass.
    int (*deadline)(void *ctx, uint16_t index, uint32_t now_us);
    void (*turn)(void *ctx, uint16_t index, int handshake);
} zn_step_engine_ops_t;

typedef struct {
    void (*lock)(void *ctx); // the port (lwIP) lock
    void (*unlock)(void *ctx);
    uint32_t (*now_us)(void *ctx); // wrapping monotonic microseconds
} zn_step_port_ops_t;

typedef struct {
    zn_step_schedule_ops_t schedule;
    zn_step_engine_ops_t engine;
    zn_step_port_ops_t port;
    void *schedule_ctx;
    void *engine_ctx;
    void *port_ctx;
} zn_step_ops_t;

// Measurements, read with zn_step_stats when no step runs. Times are
// microseconds from now_us.
typedef struct {
    uint32_t steps;          // calls that ran
    uint32_t refused;        // reentrant calls refused
    uint32_t last_us;        // duration of the latest step
    uint32_t max_us;         // longest step
    uint32_t passes;         // passes begun
    uint32_t resumes;        // steps that started with a pass open
    uint32_t work;           // schedule work run, all steps
    uint32_t max_work;       // most schedule work in one step
    uint32_t closes;         // closes released
    uint32_t commands;       // commands handed to the engine
    uint32_t queue_peak;     // most queue descriptors in use at a step start
    uint32_t items_peak;     // most queue items taken in one step
    uint32_t pending_peak;   // most completion slots pending at one snapshot
    uint32_t signals;        // zn_step_port_signal calls recorded
} zn_step_stats_t;

typedef struct {
    uint32_t generation;
    uint32_t flags;
    uint32_t count; // 0 when the slot is empty
} zn_step_slot_t;

typedef struct {
    zn_step_ops_t ops;
    zn_queue_t *queue;
    zn_step_slot_t slots[ZN_STEP_INDICES]; // under the port lock
    uint32_t signals;                      // under the port lock
    uint8_t running;
    uint8_t pass_open;
    uint8_t stopped;
    zn_step_stats_t stats;
} zn_step_t;

// INVALID if a hook or the queue is missing.
zn_status_t zn_step_init(zn_step_t *s, const zn_step_ops_t *ops, zn_queue_t *queue);

// Port side. Call with the port lock held, from any core. Merges flags into
// the slot of index; a new generation replaces what the slot held. INVALID
// for an index out of range or zero flags.
zn_status_t zn_step_port_signal(zn_step_t *s, uint16_t index, uint32_t generation,
                                uint32_t flags);

// Core 0 only. Runs one step with a time budget in microseconds; schedule
// work stops at the first piece that ends at or after the budget, and at
// least one piece runs. OK, or BUSY when called from inside a step.
zn_status_t zn_step_run(zn_step_t *s, uint32_t budget_us);

// A copy of the measurements.
void zn_step_stats(const zn_step_t *s, zn_step_stats_t *out);

#endif // ZENIBA_NET_STEP_H
