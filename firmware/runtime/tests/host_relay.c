// SPDX-License-Identifier: Apache-2.0
//
// Host test of zeniba_relay.c against the host build of the Rust supervisor.
// The test plays the worker on core 1 by hand and drives a simulated clock,
// so it can hold a worker callback past the drain bound and check that the
// Stop handshake completes from the background without another run().

#include <stdio.h>
#include <string.h>

#include "zeniba_relay.h"

static int failures;

#define CHECK(cond) do { \
        if (!(cond)) { \
            fprintf(stderr, "%s:%d: check failed: %s\n", __FILE__, __LINE__, #cond); \
            failures++; \
        } \
} while (0)

#define OWNER_APP 1
#define CHILD_APP 2

static uint32_t now_us;
static uint32_t kicks;
// Instance roots per slot, as the dispatchers set and clear them.
static bool roots[2];
// The foreground raises KeyboardInterrupt on its next event.
static bool owner_interrupts;
static uint32_t child_generation;
// Called at every idle step of the drain, standing in for core 1.
static void (*on_idle)(void);

uint32_t zr_port_lock(void) {
    return 0;
}

void zr_port_unlock(uint32_t state) {
    (void)state;
}

uint32_t zr_port_now_us(void) {
    return now_us;
}

void zr_port_wake_worker(void) {
}

void zr_port_kick(void) {
    kicks++;
}

void zr_port_idle(void) {
    now_us += 1000;
    if (on_idle) {
        on_idle();
    }
}

static void echo(const zeniba_command_t *cmd, zeniba_ack_t *ack, uint8_t status, uint32_t detail) {
    *ack = (zeniba_ack_t){
        .kind = cmd->kind, .slot = cmd->slot, .status = status, .reserved = 0,
        .generation = cmd->generation, .seq = cmd->seq, .detail = detail,
    };
}

// The foreground: an owner that spawns a worker from start and raises
// KeyboardInterrupt when told to.
void zr_port_dispatch_foreground(const zeniba_command_t *cmd, zeniba_ack_t *ack) {
    echo(cmd, ack, ZENIBA_STATUS_CONTINUE, 0);
    switch (cmd->kind) {
        case ZENIBA_COMMAND_LAUNCH:
            roots[0] = true;
            CHECK(zeniba_sv_spawn_worker(cmd->slot, cmd->generation, CHILD_APP, &child_generation) == ZENIBA_OK);
            break;
        case ZENIBA_COMMAND_EVENT:
            if (owner_interrupts) {
                ack->status = ZENIBA_STATUS_RAISED;
                ack->detail = ZENIBA_ERROR(ZENIBA_EXC_KEYBOARD_INTERRUPT, 10);
            }
            break;
        case ZENIBA_COMMAND_STOP:
            roots[0] = false;
            break;
    }
}

// The worker on core 1: takes one command, runs it, and either posts the ack
// or keeps it, as a callback that has not returned yet.
static bool worker_take(zeniba_command_t *cmd) {
    return zr_worker_take(cmd);
}

static void worker_finish(const zeniba_command_t *cmd) {
    zeniba_ack_t ack;
    echo(cmd, &ack, ZENIBA_STATUS_CONTINUE, 0);
    if (cmd->kind == ZENIBA_COMMAND_LAUNCH) {
        roots[1] = true;
    } else if (cmd->kind == ZENIBA_COMMAND_STOP) {
        roots[1] = false;
    }
    zr_worker_post(&ack);
}

static void worker_step(void) {
    zeniba_command_t cmd;
    if (worker_take(&cmd)) {
        worker_finish(&cmd);
    }
}

typedef struct {
    int started;
    int owner_raised;
    int child_owner_stopped;
    int other;
} notices_t;

static notices_t take_notices(uint32_t owner) {
    notices_t n = {0};
    zeniba_notice_t x;
    zr_drain_notices();
    while (zr_take_notice(&x)) {
        if (x.kind == ZENIBA_NOTICE_STARTED) {
            n.started++;
        } else if (x.slot == ZENIBA_SLOT_FOREGROUND && x.generation == owner && x.reason == ZENIBA_REASON_RAISED
                   && ZENIBA_ERROR_CLASS(x.detail) == ZENIBA_EXC_KEYBOARD_INTERRUPT) {
            n.owner_raised++;
        } else if (x.slot == ZENIBA_SLOT_WORKER && x.generation == child_generation
                   && x.reason == ZENIBA_REASON_OWNER_STOPPED) {
            n.child_owner_stopped++;
        } else {
            n.other++;
        }
    }
    return n;
}

// Owner launched, child launched and idle. Returns the owner generation.
static uint32_t setup(void) {
    zeniba_sv_reset();
    zr_reset();
    zr_set_worker_ready(true);
    now_us = 0;
    kicks = 0;
    roots[0] = roots[1] = false;
    owner_interrupts = false;
    on_idle = NULL;
    uint32_t owner = 0;
    CHECK(zeniba_sv_launch_foreground(OWNER_APP, &owner) == ZENIBA_OK);
    CHECK(zr_service_foreground());
    CHECK(child_generation != 0);
    CHECK(zr_service_worker(false));  // child Launch out
    worker_step();
    CHECK(zr_service_worker(false));  // its ack in
    CHECK(roots[0] && roots[1]);
    CHECK(zeniba_sv_phase(ZENIBA_SLOT_WORKER) == ZENIBA_PHASE_RUNNING);
    return owner;
}

// The child is inside a callback that runs for 3 s when the owner is
// interrupted. The drain gives up after 2 s, run() would raise, and nobody
// calls run() again. The child's return must still complete its Stop,
// release its roots and produce its notice.
static void test_long_worker_return(void) {
    uint32_t owner = setup();
    CHECK(zeniba_sv_post_event(ZENIBA_SLOT_WORKER, child_generation, 1, 1) == ZENIBA_OK);
    CHECK(zr_service_worker(false));
    zeniba_command_t long_event;
    CHECK(worker_take(&long_event) && long_event.kind == ZENIBA_COMMAND_EVENT);

    owner_interrupts = true;
    CHECK(zeniba_sv_post_event(ZENIBA_SLOT_FOREGROUND, owner, 1, 2) == ZENIBA_OK);
    CHECK(zr_service_foreground());
    CHECK(zr_stopping(ZENIBA_SLOT_FOREGROUND) && zr_stopping(ZENIBA_SLOT_WORKER));

    zr_drain_stops();
    const zr_stats_t *s = zr_stats();
    CHECK(now_us >= ZR_DRAIN_TIMEOUT_US && now_us < ZR_DRAIN_TIMEOUT_US + 5000);
    CHECK(s->drains == 1 && s->drains_late == 1 && s->drains_completed == 0);
    // The owner's Stop ran at once; the child is still stopping.
    CHECK(zeniba_sv_phase(ZENIBA_SLOT_FOREGROUND) == ZENIBA_PHASE_FREE && !roots[0]);
    CHECK(zr_stopping(ZENIBA_SLOT_WORKER) && roots[1]);
    CHECK(zr_background_pending());
    // The drain kicks core 0 itself, in case the worker posted just before
    // the flag became visible to it.
    CHECK(kicks == 1);

    // Core 0 handles the kick while the callback still runs: nothing to do.
    zr_background();
    CHECK(zr_background_pending() && zr_stopping(ZENIBA_SLOT_WORKER));

    // 1 s later the callback returns and its ack kicks core 0.
    now_us += 1000000;
    worker_finish(&long_event);
    CHECK(kicks == 2);
    zr_background();  // collects the ack and sends the Stop
    CHECK(zr_stopping(ZENIBA_SLOT_WORKER));
    zeniba_command_t stop;
    CHECK(worker_take(&stop) && stop.kind == ZENIBA_COMMAND_STOP && stop.generation == child_generation);
    worker_finish(&stop);
    CHECK(kicks == 3);
    CHECK(!roots[1]);
    zr_background();  // collects the Stop ack

    CHECK(zeniba_sv_phase(ZENIBA_SLOT_WORKER) == ZENIBA_PHASE_FREE);
    CHECK(zeniba_sv_occupant(ZENIBA_SLOT_WORKER) == 0);
    CHECK(!zr_background_pending());
    CHECK(s->drains_completed == 1 && s->acks_rejected == 0);
    notices_t n = take_notices(owner);
    CHECK(n.started == 2 && n.owner_raised == 1 && n.child_owner_stopped == 1 && n.other == 0);

    // A kick that arrives after completion does nothing.
    zr_background();
    CHECK(s->drains_completed == 1);
}

// The child returns during the drain, but its Stop then takes longer than the
// bound. The background finishes from the Stop's ack.
static int idle_steps;
static zeniba_command_t held;

static void return_once(void) {
    if (++idle_steps == 100) {
        worker_finish(&held);
    }
}

static void test_slow_stop(void) {
    uint32_t owner = setup();
    CHECK(zeniba_sv_post_event(ZENIBA_SLOT_WORKER, child_generation, 1, 1) == ZENIBA_OK);
    CHECK(zr_service_worker(false));
    CHECK(worker_take(&held));
    owner_interrupts = true;
    CHECK(zeniba_sv_post_event(ZENIBA_SLOT_FOREGROUND, owner, 1, 2) == ZENIBA_OK);
    CHECK(zr_service_foreground());

    idle_steps = 0;
    on_idle = return_once;
    zr_drain_stops();
    on_idle = NULL;
    const zr_stats_t *s = zr_stats();
    CHECK(s->drains_late == 1 && zr_background_pending());
    // The Stop went out during the drain and the worker holds it.
    zeniba_command_t stop;
    CHECK(worker_take(&stop) && stop.kind == ZENIBA_COMMAND_STOP);
    CHECK(roots[1]);
    worker_finish(&stop);
    zr_background();
    CHECK(zeniba_sv_phase(ZENIBA_SLOT_WORKER) == ZENIBA_PHASE_FREE && !roots[1]);
    CHECK(s->drains_completed == 1 && !zr_background_pending());
    notices_t n = take_notices(owner);
    CHECK(n.owner_raised == 1 && n.child_owner_stopped == 1 && n.other == 0);
}

// A worker that returns and answers its Stop within the bound needs no
// background.
static void test_prompt_return(void) {
    uint32_t owner = setup();
    CHECK(zeniba_sv_post_event(ZENIBA_SLOT_WORKER, child_generation, 1, 1) == ZENIBA_OK);
    CHECK(zr_service_worker(false));
    CHECK(worker_take(&held));
    owner_interrupts = true;
    CHECK(zeniba_sv_post_event(ZENIBA_SLOT_FOREGROUND, owner, 1, 2) == ZENIBA_OK);
    CHECK(zr_service_foreground());
    worker_finish(&held);
    on_idle = worker_step;
    zr_drain_stops();
    on_idle = NULL;
    const zr_stats_t *s = zr_stats();
    CHECK(s->drains == 1 && s->drains_late == 0 && kicks == 0);
    CHECK(zeniba_sv_phase(ZENIBA_SLOT_WORKER) == ZENIBA_PHASE_FREE && !roots[1]);
    CHECK(!zr_background_pending());
    notices_t n = take_notices(owner);
    CHECK(n.owner_raised == 1 && n.child_owner_stopped == 1 && n.other == 0);
}

int main(void) {
    test_long_worker_return();
    test_slow_stop();
    test_prompt_return();
    if (failures) {
        fprintf(stderr, "host_relay: %d failures\n", failures);
        return 1;
    }
    printf("host_relay: ok\n");
    return 0;
}
