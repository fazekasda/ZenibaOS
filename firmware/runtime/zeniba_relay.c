// SPDX-License-Identifier: Apache-2.0
//
// Core 0's relay between the Rust supervisor and the dispatchers. See
// zeniba_relay.h and docs/threaded-vm.md#adapter-design.

#include "zeniba_relay.h"

#include <string.h>

static zr_mailbox_t box;
static zr_stats_t stats;
static zeniba_notice_t notices[ZR_NOTICE_RING];
static uint32_t notice_head, notice_count;
// Core 0 only: a command is in the mailbox or running on the worker.
static bool worker_outstanding;
// Written by core 1 when its loop starts, cleared by zr_reset().
static bool worker_ready;
// A drain ran out of time and the background owes the Stop handshakes.
static bool background;

static void store(bool *flag, bool value) {
    __atomic_store_n(flag, value, __ATOMIC_SEQ_CST);
}

static bool load(const bool *flag) {
    return __atomic_load_n(flag, __ATOMIC_SEQ_CST);
}

void zr_reset(void) {
    uint32_t s = zr_port_lock();
    memset(&box, 0, sizeof(box));
    zr_port_unlock(s);
    memset(&stats, 0, sizeof(stats));
    notice_head = notice_count = 0;
    worker_outstanding = false;
    store(&worker_ready, false);
    store(&background, false);
}

void zr_set_worker_ready(bool ready) {
    store(&worker_ready, ready);
}

bool zr_worker_ready(void) {
    return load(&worker_ready);
}

bool zr_background_pending(void) {
    return load(&background);
}

const zr_stats_t *zr_stats(void) {
    return &stats;
}

bool zr_stopping(uint8_t slot) {
    return zeniba_sv_phase(slot) == ZENIBA_PHASE_STOPPING;
}

static void acknowledge(const zeniba_ack_t *ack) {
    int32_t rc = zeniba_sv_acknowledge(ack);
    if (rc != ZENIBA_OK) {
        stats.acks_rejected++;
        stats.last_ack_error = (uint32_t)rc;
    }
}

void zr_drain_notices(void) {
    zeniba_notice_t n;
    while (zeniba_sv_take_notice(&n) == 1) {
        if (notice_count == ZR_NOTICE_RING) {
            stats.notices_dropped++;
            continue;
        }
        notices[(notice_head + notice_count) % ZR_NOTICE_RING] = n;
        notice_count++;
    }
}

bool zr_take_notice(zeniba_notice_t *notice) {
    if (notice_count == 0) {
        return false;
    }
    *notice = notices[notice_head];
    notice_head = (notice_head + 1) % ZR_NOTICE_RING;
    notice_count--;
    return true;
}

// Collects the worker's ack and hands it its next command. With
// `stops_only`, a new command goes out only while the worker is stopping, so
// it can only be the Stop. Returns true if anything moved.
bool zr_service_worker(bool stops_only) {
    bool moved = false;
    if (worker_outstanding) {
        zeniba_ack_t ack;
        bool have = false;
        uint32_t s = zr_port_lock();
        if (box.ack_full) {
            ack = box.ack;
            box.ack_full = false;
            have = true;
        }
        zr_port_unlock(s);
        if (have) {
            worker_outstanding = false;
            acknowledge(&ack);
            moved = true;
        }
    }
    if (!worker_outstanding && load(&worker_ready) && (!stops_only || zr_stopping(ZENIBA_SLOT_WORKER))) {
        zeniba_command_t cmd;
        if (zeniba_sv_next_command(ZENIBA_SLOT_WORKER, &cmd) == 1) {
            uint32_t s = zr_port_lock();
            box.command = cmd;
            box.command_full = true;
            zr_port_unlock(s);
            zr_port_wake_worker();
            worker_outstanding = true;
            moved = true;
        }
    }
    return moved;
}

bool zr_service_foreground(void) {
    zeniba_command_t cmd;
    if (zeniba_sv_next_command(ZENIBA_SLOT_FOREGROUND, &cmd) != 1) {
        return false;
    }
    zeniba_ack_t ack;
    zr_port_dispatch_foreground(&cmd, &ack);
    acknowledge(&ack);
    return true;
}

// Answers what the drain can: the worker's ack and Stop, and the
// foreground's Stop. Returns true if anything moved.
static bool service_stops(void) {
    bool moved = zr_service_worker(true);
    if (zr_stopping(ZENIBA_SLOT_FOREGROUND)) {
        moved |= zr_service_foreground();
    }
    zr_drain_notices();
    return moved;
}

static bool any_stopping(void) {
    return zr_stopping(ZENIBA_SLOT_FOREGROUND) || zr_stopping(ZENIBA_SLOT_WORKER);
}

// A foreground that raised KeyboardInterrupt is stopping, and so is a worker
// it owned. The foreground's Stop runs at once on core 0. The worker's Stop
// goes out when its current callback returns. Nothing else is dispatched. A
// worker still inside a callback after ZR_DRAIN_TIMEOUT_US is left to the
// background: from then on every ack the worker posts kicks core 0, which
// collects it and sends the Stop from system context, without another run().
void zr_drain_stops(void) {
    if (!any_stopping()) {
        return;
    }
    stats.drains++;
    uint32_t began = zr_port_now_us();
    while (any_stopping()) {
        if (!service_stops()) {
            if (zr_port_now_us() - began >= ZR_DRAIN_TIMEOUT_US) {
                stats.drains_late++;
                // Set the flag before the kick. A worker that posted its ack
                // before it could see the flag is covered by this kick, and
                // one that posts later sees the flag and kicks itself.
                store(&background, true);
                zr_port_kick();
                return;
            }
            zr_port_idle();
        }
    }
}

void zr_background(void) {
    if (!load(&background)) {
        return;
    }
    service_stops();
    if (!any_stopping()) {
        store(&background, false);
        stats.drains_completed++;
    }
    // Otherwise the worker's next ack kicks again.
}

bool zr_worker_take(zeniba_command_t *cmd) {
    bool have = false;
    uint32_t s = zr_port_lock();
    if (box.command_full) {
        *cmd = box.command;
        box.command_full = false;
        have = true;
    }
    zr_port_unlock(s);
    return have;
}

void zr_worker_post(const zeniba_ack_t *ack) {
    uint32_t s = zr_port_lock();
    box.ack = *ack;
    box.ack_full = true;
    zr_port_unlock(s);
    if (load(&background)) {
        zr_port_kick();
    }
}
