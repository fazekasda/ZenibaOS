// SPDX-License-Identifier: Apache-2.0
//
// Core 0's relay between the Rust supervisor and the two dispatchers: the
// worker mailbox, the notice ring, the Stop drain that runs before an
// exception leaves run(), and the background completion of a drain that ran
// out of time. It does not depend on MicroPython. zeniba_runtime.c supplies
// the zr_port_* functions on the badge, and tests/host_relay.c supplies them
// on the host with a simulated worker and clock.

#ifndef ZENIBA_RELAY_H
#define ZENIBA_RELAY_H

#include <stdbool.h>
#include <stdint.h>

#include "zeniba_supervisor.h"

#define ZR_NOTICE_RING 16
// How long the drain waits for the worker's current callback to return
// before the exception leaves run() and the background finishes the Stop.
#define ZR_DRAIN_TIMEOUT_US 2000000u

// The one-entry mailbox between core 0 and the worker on core 1. Guarded by
// zr_port_lock().
typedef struct {
    zeniba_command_t command;
    zeniba_ack_t ack;
    bool command_full;
    bool ack_full;
} zr_mailbox_t;

typedef struct {
    uint32_t drains;            // exceptional exits from run() with Stops to answer
    uint32_t drains_late;       // drains that ran out of time
    uint32_t drains_completed;  // late drains finished later by the background
    uint32_t acks_rejected;
    uint32_t last_ack_error;
    uint32_t notices_dropped;
} zr_stats_t;

// Port functions.
uint32_t zr_port_lock(void);
void zr_port_unlock(uint32_t state);
uint32_t zr_port_now_us(void);
// Runs a foreground command on the calling core and fills in its ack.
void zr_port_dispatch_foreground(const zeniba_command_t *cmd, zeniba_ack_t *ack);
// Wakes the worker after a command was posted.
void zr_port_wake_worker(void);
// Asks core 0 to call zr_background() soon, from system context outside
// run(). Callable from either core.
void zr_port_kick(void);
// Called while the drain waits for the worker.
void zr_port_idle(void);

// Core 0 only, except where noted.
void zr_reset(void);
void zr_set_worker_ready(bool ready);  // either core
bool zr_worker_ready(void);            // either core
bool zr_stopping(uint8_t slot);
bool zr_service_worker(bool stops_only);
bool zr_service_foreground(void);
void zr_drain_notices(void);
bool zr_take_notice(zeniba_notice_t *notice);
// Answers the Stops an exception left behind, waiting up to
// ZR_DRAIN_TIMEOUT_US for the worker's current callback. If the worker is
// still busy then, the background finishes the handshake and the caller
// need not call run() again.
void zr_drain_stops(void);
// Finishes a late drain. Core 0 calls it from system context when kicked.
// Does nothing while no drain is pending.
void zr_background(void);
bool zr_background_pending(void);  // either core
const zr_stats_t *zr_stats(void);

// Core 1. The worker takes one command at a time and posts its ack.
bool zr_worker_take(zeniba_command_t *cmd);
void zr_worker_post(const zeniba_ack_t *ack);

#endif // ZENIBA_RELAY_H
