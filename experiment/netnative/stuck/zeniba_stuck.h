// SPDX-License-Identifier: Apache-2.0
//
// K16: the timing rules of a stuck app, with the clock given by the caller.
#ifndef ZENIBA_STUCK_H
#define ZENIBA_STUCK_H

#include <stdbool.h>
#include <stdint.h>

#define ZHS_SAMPLE_MS 50
// HOME held while one span of guest code runs.
#define ZHS_INTERRUPT_US 2000000u
#define ZHS_ABORT_US 4000000u
#define ZHS_REBOOT_US 10000000u
// A worker that stays in STOPPING. The grace is the shell's STOP_MS.
#define ZHS_GRACE_US 3000000u
#define ZHS_RETRY_US 500000u
#define ZHS_RETRIES 3

typedef enum {
    ZHS_NONE,
    ZHS_INTERRUPT, // raise KeyboardInterrupt
    ZHS_ABORT,     // abort the VM, then soft reset
    ZHS_REBOOT,    // HOME was released after ZHS_REBOOT_US: reboot the chip
    ZHS_OFFER,     // the worker ignores its stop: offer a VM restart
} zhs_action_t;

typedef struct {
    uint32_t seq, since;
    uint8_t stage; // 0, then 1 after the interrupt, 2 after the abort, 3 at 10 s
    uint8_t released; // samples in a row with HOME up
} zhs_hold_t;

// seq numbers the span of guest code that is running, 0 when none is.
zhs_action_t zhs_hold(zhs_hold_t *h, bool home, uint32_t seq, uint32_t now_us);

// The spans of guest code on core 0: a foreground callback, a scheduled
// callback or a finaliser. Only the outermost one is numbered, so a callback
// nested in it neither restarts nor ends its time, and a chain of separate
// ones never adds up.
typedef struct {
    uint32_t count;
    uint8_t depth;
} zhs_span_t;

// Returns the number of the outermost span that is now running.
uint32_t zhs_enter(zhs_span_t *s);
// True when this ended the outermost span.
bool zhs_leave(zhs_span_t *s);

typedef struct {
    uint32_t gen, at;
    uint8_t tries;
    bool offered;
} zhs_worker_t;

// gen is the worker's generation while it is stopping, 0 otherwise.
zhs_action_t zhs_worker(zhs_worker_t *w, uint32_t gen, uint32_t now_us);

#endif
