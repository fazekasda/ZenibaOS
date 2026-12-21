// SPDX-License-Identifier: Apache-2.0
//
// Core 0 dispatch of the radio service (plan row N88, admission and ordering
// N90). The radio service adapter (znet_radio_service.h) touches hardware only on
// core 0 (the board's ZRB_HW_CORE rule). A guest on core 1 must therefore not run
// the adapter itself: this table carries its call to core 0 and returns the answer.
//
//   znr_bind(znr_radio_dispatch_table(), NULL);   what the guests call
//   znr_radio_dispatch_poll();                    core 0, once per service step
//
// Two independent pieces of state, each changed by one core at a time:
//
//   Admission (admit): open or closed. Core 0 closes it (znr_radio_dispatch_close)
//     and reopens it (znr_radio_dispatch_reopen). Core 1 only reads it.
//   Mailbox (state): IDLE, POSTED, TAKEN, DONE or ABANDONED. The transitions:
//     core 1  IDLE  -> POSTED     publishes a call (write the call, then CAS)
//     core 0  POSTED -> TAKEN     takes it (poll; only while admission is open)
//     core 0  TAKEN -> DONE       writes the answer (CAS, release)
//     core 1  DONE  -> IDLE       reads the answer and frees the mailbox
//     core 1  TAKEN -> ABANDONED  gives up after the taken bound (see below)
//     core 0  ABANDONED -> IDLE   the call finished: the answer is discarded
//     core 0  POSTED -> IDLE      drops a call it did not take (close or drop)
//     core 1  POSTED -> IDLE      gives up on a call not taken in time
//   Every CAS that moves out of POSTED or TAKEN has exactly one winner, so a
//   call is taken, dropped or given up exactly once.
//
// Ordering (C11 <stdatomic.h>, every admission and state access is seq_cst).
//   Publish: core 1 writes the call, CASes IDLE -> POSTED, then reads admit again.
//   Close: core 0 stores admit = closed, then reads state and drops a POSTED call.
//   These are the two halves of a store-buffering pattern, so at least one side
//   sees the other: either the publish sees the close and retracts, or the close
//   sees the publish and drops it. A call published after the close is never
//   taken, because poll refuses to take while admission is closed. The in-flight
//   counter covers the whole post, so reopen and the idle wait see every caller
//   that may still touch the mailbox.
//
// Close never changes an answer. A DONE state survives close, and the caller
// reads its answer, as it would have without the close.
//
// Bounds. Core 1 waits at most ZRD_WAIT_MS for a POSTED call to be taken. A wait
// that ends unanswered returns ZNR_E_BUSY, and the adapter never sees that call.
// After core 0 takes a call, core 1 waits at most ZRD_TAKEN_WAIT_MS for the
// answer. When that bound passes, core 1 moves the call to ABANDONED and returns
// ZNR_E_BUSY. Core 0 still runs the call to its end (the adapter's own deadlines
// bound it), then discards the answer and frees the mailbox. The adapter may have
// taken effect even though the guest got BUSY, so a guest must read the service
// state before it retries a claim or switch. Clients are capped at
// ZNR_CLIENTS_MAX. Each answer carries the sequence number of the call it answers,
// and core 1 discards an answer with another number as stale.
//
// Void calls (reset, owner stop, force stop). These return nothing. When core 0
// does not take one in time it never runs, and the caller learns nothing: the call
// is counted in void_timeouts. When the bound passes after core 0 took it, the call
// ran and is counted in abandoned. A lifecycle that depends on the call must run
// the adapter's own call from core 0 (not through the dispatch) or check the
// counters and treat the teardown as not done.
//
// Core 0 only. znr_radio_dispatch_poll(), _drop(), _close(), _wait_idle() and
// _reopen() must run on ZRB_HW_CORE. A poll on any other core changes nothing and
// counts as wrong_core.
//
// Secrets. The switch target is copied into the mailbox and wiped by the core
// that used it, both after the call and when it is dropped or abandoned.

#ifndef ZENIBA_NET_RADIO_DISPATCH_H
#define ZENIBA_NET_RADIO_DISPATCH_H

#include <stdbool.h>
#include <stdint.h>

#include "znet_radio.h"

// Longest wait of a core 1 call for core 0 to take it, in milliseconds. A port
// may define it; the host test uses a short value.
#ifndef ZRD_WAIT_MS
#define ZRD_WAIT_MS 200u
#endif

// Longest wait of a core 1 call for the answer once core 0 has taken it, in
// milliseconds. This is provisional: the longest adapter entry must be measured on
// the board before the dispatch is wired (runtime acceptance). A host test sets a
// short value.
#ifndef ZRD_TAKEN_WAIT_MS
#define ZRD_TAKEN_WAIT_MS 30000u
#endif

// What a spinning core 1 does between two reads of the mailbox.
#ifndef ZRD_RELAX
#define ZRD_RELAX() __asm__ volatile("" ::: "memory")
#endif

// Test seam. A host test defines it before including this file to pause a core 1
// caller at a named point and interleave core 0 deterministically. The points:
// "admitted" (admission passed, before the publish), "published" (the call is
// POSTED, before the admission re-check) and "wait" (each pass of the core 1 wait
// loop). The default does nothing.
#ifndef ZRD_HOOK
#define ZRD_HOOK(point) ((void)0)
#endif

typedef struct {
    uint32_t direct;    // calls made on core 0, run at once
    uint32_t posted;    // calls published by core 1 (includes ones retracted at once)
    uint32_t served;    // posted calls core 0 took and ran
    uint32_t timeouts;  // core 1 calls that gave up before core 0 took them
    uint32_t abandoned; // core 1 calls that gave up after core 0 took them: the call ran,
                        // the answer was discarded
    uint32_t dropped;   // published calls that core 0 dropped (close or drop) before taking
    uint32_t busy;      // core 1 calls refused: admission closed, mailbox not idle, or retracted
    uint32_t stale;     // answers with another sequence number, discarded
    uint32_t void_timeouts; // reset, owner stop or force stop that core 1 gave up on:
                            // the call never ran, and the caller got no answer
    uint32_t wrong_core;    // znr_radio_dispatch_poll() called off core 0: ignored
} znr_dispatch_stats_t;

// The service table to bind. Its functions run the adapter on core 0 and
// post to core 0 from any other core. Its ctx is not used.
const znr_service_t *znr_radio_dispatch_table(void);

// Core 0 only, never inside an adapter entry: runs the posted call, if any, while
// admission is open. Does nothing while admission is closed.
void znr_radio_dispatch_poll(void);

// Core 0 only: drops a posted call that core 0 has not taken, so it is never
// run. Returns whether a call was dropped. Admission stays as it is: a lifecycle
// that must stop the mailbox uses znr_radio_dispatch_close instead.
bool znr_radio_dispatch_drop(void);

// Core 0 only. Closes admission (a seq_cst store), then drops a POSTED call. A DONE
// answer is left for its caller. Every later post is refused with BUSY, and no
// call published after the close is taken. Returns false only if core 0 sees a
// TAKEN or ABANDONED mailbox, which cannot happen outside poll; the caller then
// fails closed. Admission stays closed until reopened.
bool znr_radio_dispatch_close(void);

// Core 0 only. Waits at most wait_ms (on zrb_now_ms) until no core 1 caller is
// inside post. It never waits for an answer. Returns false on timeout.
bool znr_radio_dispatch_wait_idle(uint32_t wait_ms);

// Core 0 only. Reopens admission. Waits at most wait_ms (on zrb_now_ms) for no
// core 1 caller to be inside post and for the mailbox to be IDLE, then stores
// admission open and returns true. Returns false on timeout, with admission
// still closed, so a caller that needs admission open must check the result.
bool znr_radio_dispatch_reopen(uint32_t wait_ms);

znr_dispatch_stats_t znr_radio_dispatch_stats(void);

#endif // ZENIBA_NET_RADIO_DISPATCH_H
