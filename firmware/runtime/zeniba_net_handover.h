// SPDX-License-Identifier: Apache-2.0
//
// The worker handover of the native legacy network facade (task N44): puts
// znlg_facade() of zeniba_net_legacy.c into the worker's module cache as
// "zeniba_net" and then tells the worker with EV_NET (0x4E10). It replaces
// hand_over() of experiment/refapps/zeniba_netapi.py, the step hook that V1
// froze into the U04 image, and keeps its rules:
//
//  - Only the worker slot, and only once its start() has returned
//    (ZENIBA_PHASE_RUNNING) and a network service exists. A worker that boots
//    before the service gets the facade when the service starts.
//  - One install and one EV_NET per (worker generation, service). A worker
//    must not use the network before EV_NET arrives.
//
// Where it differs from V1, on purpose:
//
//  - The install runs on the worker's own dispatcher. The module cache is a
//    plain dict that the worker's imports read on core 1 without a lock, and
//    V1's Python step hook wrote it from core 0 while the worker could be
//    inside a callback. Here core 0 opens one ZO_KIND_NATIVE operation for the
//    worker and signals it. The dispatcher runs the install as a callback of
//    that operation, between two of the worker's own callbacks, and gives the
//    entry back. Core 0 posts EV_NET only after it saw the install, so the
//    event can never overtake the facade.
//  - A refused post (the worker's event queue is full) is retried on the next
//    step. V1 recorded the generation as handed over whatever the post
//    returned and never retried, so a full queue left the worker without
//    EV_NET for good (experiment/netnative/test/system/handover_queue.py).
//    The facade that is installed stays; a retry never installs again and a
//    post that succeeded is never repeated.
//  - The generation is checked again at the install and at the post. A worker
//    that was replaced in between is not given the old install, and an event
//    for a replaced generation is refused by the supervisor and dropped here.
//
// Caller duties (N45 wires them into the native boot, step and shutdown):
//  - znh_reset() when the VM starts, before the first step.
//  - znh_service_started() when a native network service exists and
//    znlg_bind() has bound it, znh_service_stopped() when it is quiesced. A
//    service that starts again, for example after Sleep or USB, gets the
//    running worker once more: the facade object is the same, EV_NET is posted
//    again, and the worker learns that the network came back.
//  - znh_step() from core 0 between dispatcher runs, as often as the shell's
//    step hook ran. It never blocks and calls no guest code.
//
// Cost. The install needs one free operation entry of the worker for the
// length of one dispatcher turn. A worker that holds all ZO_PER_SLOT (8)
// entries gets the facade as soon as it frees one; znh_stats().open_refused
// counts the steps that found none. Ordinary transfers use no entry
// (zeniba_net_legacy.h).
//
// This file also supplies znlg_port_post() of the legacy facade, over
// zeniba_sv_post_event(): the one place that maps supervisor codes to the
// facade's POST_OK, POST_FULL and POST_STALE.

#ifndef ZENIBA_NET_HANDOVER_H
#define ZENIBA_NET_HANDOVER_H

#include <stdint.h>

// ZENIBA_SLOT_WORKER, zeniba_supervisor.h.
#define ZNH_SLOT 1

typedef struct {
    uint32_t steps;          // znh_step() calls
    uint32_t opened;         // install operations opened
    uint32_t open_refused;   // no free operation entry, or the VM is ending
    uint32_t open_failed;    // opening the entry raised (no memory)
    uint32_t installed;      // installs run by the dispatcher
    uint32_t install_failed; // the dict store raised (no memory)
    uint32_t install_stale;  // the callback ran for a record that is gone
    uint32_t posts;          // EV_NET posts that the supervisor accepted
    uint32_t post_full;      // posts refused with a full queue, retried
    uint32_t post_stale;     // posts for a worker that was gone
    uint32_t dropped;        // records dropped for a replaced or stopped worker
} znh_stats_t;

// The VM starts: forgets the worker, the service and the counters.
void znh_reset(void);

// A native network service exists / was quiesced. Each start is a new service
// for the rules above.
void znh_service_started(void);
void znh_service_stopped(void);

// Core 0.
void znh_step(void);

znh_stats_t znh_stats(void);

#endif // ZENIBA_NET_HANDOVER_H
