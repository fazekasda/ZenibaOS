// SPDX-License-Identifier: Apache-2.0
//
// Core 0 dispatch of the radio service (plan row N88). The radio service
// adapter (znet_radio_service.h) touches hardware only on core 0 (the board's
// ZRB_HW_CORE rule). A guest on core 1 must therefore not run the adapter
// itself: this table carries its call to core 0 and returns the answer.
//
//   znr_bind(znr_radio_dispatch_table(), NULL);   what the guests call
//   znr_radio_dispatch_poll();                    core 0, once per service step
//
// Protocol. One call is outstanding at a time, in one shared mailbox. The
// states are IDLE, POSTED, TAKEN and DONE, and each change is made by one
// core only:
//   core 1 IDLE -> POSTED     it writes the call, then publishes it
//   core 0 POSTED -> TAKEN    it claims the call and runs the adapter entry
//   core 0 TAKEN -> DONE      it writes the answer and its sequence number
//   core 1 DONE -> IDLE       it reads the answer and frees the mailbox
// Core 1 may give up only from POSTED (CAS to IDLE), so a call it abandoned
// is never run late. Core 0 may drop a posted call (znr_radio_dispatch_drop),
// after a VM reset, the same way. Once taken, a call is run to its end: core 0
// never waits for core 1, so the wait of core 1 ends with the adapter's own
// deadlines.
//
// Bounds. Core 1 waits at most ZRD_WAIT_MS for a POSTED call to be taken. A
// wait that ends unanswered returns ZNR_E_BUSY, and the adapter never sees that
// call. Clients are capped at ZNR_CLIENTS_MAX. Each answer carries the sequence
// number of the call it answers, and core 1 discards an answer with another
// number as stale.
//
// After TAKEN. Once core 0 has taken a call, core 1 waits for its answer with no
// deadline of its own. This is bounded only by the adapter entry that core 0
// runs, which is itself bounded by the adapter's deadlines and the driver's
// calls. That bound must be shown on hardware before the dispatch is wired
// (acceptance item in znet_radio_runtime.h); the host test cannot show it.
//
// Void calls (reset, owner stop, force stop). These return nothing. When core 0
// does not take one in time it never runs, and the caller learns nothing: the
// call is counted in void_timeouts. A lifecycle that depends on the call, such
// as shutdown, Sleep or USB handoff, must run the adapter's own call from core 0
// (not through the dispatch) or must check the counter and treat the teardown
// as not done. The image must not rely on a silent void timeout to end a
// session.
//
// Core 0 only. znr_radio_dispatch_poll() and znr_radio_dispatch_drop() must run
// on ZRB_HW_CORE. A poll on any other core changes nothing and counts as
// wrong_core.
//
// Secrets. The switch target is copied into the mailbox and wiped by the core
// that used it, both after the call and when it is dropped.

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

// What a spinning core 1 does between two reads of the mailbox.
#ifndef ZRD_RELAX
#define ZRD_RELAX() __asm__ volatile("" ::: "memory")
#endif

typedef struct {
    uint32_t direct;    // calls made on core 0, run at once
    uint32_t posted;    // calls posted by core 1
    uint32_t served;    // posted calls core 0 ran
    uint32_t timeouts;  // core 1 calls that gave up before core 0 took them
    uint32_t dropped;   // posted calls core 0 dropped
    uint32_t busy;      // core 1 calls refused because the mailbox was taken
    uint32_t stale;     // answers with another sequence number, discarded
    uint32_t void_timeouts; // reset, owner stop or force stop that core 1 gave up on:
                            // the call never ran, and the caller got no answer
    uint32_t wrong_core;    // znr_radio_dispatch_poll() called off core 0: ignored
} znr_dispatch_stats_t;

// The service table to bind. Its functions run the adapter on core 0 and
// post to core 0 from any other core. Its ctx is not used.
const znr_service_t *znr_radio_dispatch_table(void);

// Core 0 only, never inside an adapter entry: runs the posted call, if any.
void znr_radio_dispatch_poll(void);

// Core 0 only: drops a posted call that core 0 has not taken, so it is never
// run. Returns whether a call was dropped. Admission stays open: a lifecycle that
// must stop the mailbox uses znr_radio_dispatch_close instead.
bool znr_radio_dispatch_drop(void);

// Admission (N89). znr_radio_dispatch_close() is core 0 only. It moves the mailbox
// to CLOSED with a compare-and-swap, so every later post is refused with BUSY
// and no post can publish a call after it. A call posted before the close and not
// yet taken is dropped (stats.dropped). Taken is impossible here, because core 0
// is not inside serve(); the function returns false if it sees TAKEN anyway.
// Close is not undone, except by reopen.
bool znr_radio_dispatch_close(void);

// Core 0 only. Waits at most wait_ms (on zrb_now_ms) until no core 1 caller is
// inside post. It never waits for an answer. Returns false on timeout.
bool znr_radio_dispatch_wait_idle(uint32_t wait_ms);

// Core 0 only. Reopens a closed mailbox to IDLE. Refused (false, nothing changes)
// while a core 1 caller is inside post or the mailbox is not CLOSED. A reset uses
// it: close, wait idle, reset the table, reopen.
bool znr_radio_dispatch_reopen(void);

znr_dispatch_stats_t znr_radio_dispatch_stats(void);

#endif // ZENIBA_NET_RADIO_DISPATCH_H
