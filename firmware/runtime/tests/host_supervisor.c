// SPDX-License-Identifier: Apache-2.0
//
// Host test of the C/Rust boundary. Links the supervisor built with the `vm`
// feature for the host and drives it only through zeniba_supervisor.h, the
// same way zeniba_runtime.c does: every acknowledgement echoes kind, slot,
// generation and seq from its command.

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "zeniba_supervisor.h"

static int failures;

#define CHECK(cond) do { \
        if (!(cond)) { \
            fprintf(stderr, "%s:%d: check failed: %s\n", __FILE__, __LINE__, #cond); \
            failures++; \
        } \
} while (0)

static zeniba_command_t next(uint8_t slot) {
    zeniba_command_t cmd;
    memset(&cmd, 0xee, sizeof(cmd));
    int32_t rc = zeniba_sv_next_command(slot, &cmd);
    CHECK(rc == 1);
    CHECK(cmd.slot == slot);
    CHECK(cmd.generation != 0 && cmd.seq != 0);
    return cmd;
}

static zeniba_ack_t echo(const zeniba_command_t *cmd, uint8_t status, uint32_t detail) {
    zeniba_ack_t ack = {
        .kind = cmd->kind, .slot = cmd->slot, .status = status, .reserved = 0,
        .generation = cmd->generation, .seq = cmd->seq, .detail = detail,
    };
    return ack;
}

static int32_t ack(const zeniba_command_t *cmd, uint8_t status, uint32_t detail) {
    zeniba_ack_t a = echo(cmd, status, detail);
    return zeniba_sv_acknowledge(&a);
}

int main(void) {
    zeniba_sv_reset();
    CHECK(zeniba_sv_launch_pending() == 0);
    uint32_t fg = 0, worker = 0;
    CHECK(zeniba_sv_launch_foreground(1, &fg) == ZENIBA_OK && fg == 1);
    CHECK(zeniba_sv_launch_pending() == 1);
    CHECK(zeniba_sv_spawn_worker(ZENIBA_REQUESTER_SYSTEM, 0, 2, &worker) == ZENIBA_OK && worker == 1);
    uint32_t again = 77;
    CHECK(zeniba_sv_spawn_worker(ZENIBA_REQUESTER_SYSTEM, 0, 2, &again) == ZENIBA_ERR_BUSY && again == 0);

    zeniba_command_t fl = next(ZENIBA_SLOT_FOREGROUND);
    zeniba_command_t wl = next(ZENIBA_SLOT_WORKER);
    CHECK(fl.kind == ZENIBA_COMMAND_LAUNCH && fl.arg == 1 && fl.event_kind == 0);
    CHECK(wl.kind == ZENIBA_COMMAND_LAUNCH && wl.arg == 2);
    zeniba_command_t none;
    CHECK(zeniba_sv_next_command(ZENIBA_SLOT_WORKER, &none) == 0);
    CHECK(zeniba_sv_launch_pending() == 1);
    CHECK(ack(&wl, ZENIBA_STATUS_CONTINUE, 0) == ZENIBA_OK);
    CHECK(zeniba_sv_launch_pending() == 1);
    CHECK(ack(&fl, ZENIBA_STATUS_CONTINUE, 0) == ZENIBA_OK);
    // U01: no launch is pending, so the registry may change.
    CHECK(zeniba_sv_launch_pending() == 0);

    // Worker and foreground events are in flight together; the foreground raises.
    CHECK(zeniba_sv_post_event(ZENIBA_SLOT_FOREGROUND, fg, 1, 10) == ZENIBA_OK);
    CHECK(zeniba_sv_post_event(ZENIBA_SLOT_WORKER, worker, 1, 11) == ZENIBA_OK);
    zeniba_command_t fe = next(ZENIBA_SLOT_FOREGROUND);
    zeniba_command_t we = next(ZENIBA_SLOT_WORKER);
    CHECK(fe.kind == ZENIBA_COMMAND_EVENT && fe.event_kind == 1 && fe.arg == 10);
    CHECK(we.arg == 11 && we.seq != wl.seq);

    // A replay of the launch acknowledgement and a wrong seq are both rejected.
    CHECK(ack(&wl, ZENIBA_STATUS_CONTINUE, 0) == ZENIBA_ERR_UNEXPECTED);
    zeniba_ack_t bad = echo(&we, ZENIBA_STATUS_CONTINUE, 0);
    bad.seq++;
    CHECK(zeniba_sv_acknowledge(&bad) == ZENIBA_ERR_UNEXPECTED);
    bad = echo(&we, ZENIBA_STATUS_CONTINUE, 0);
    bad.reserved = 1;
    CHECK(zeniba_sv_acknowledge(&bad) == ZENIBA_ERR_MALFORMED);

    uint32_t detail = ZENIBA_ERROR(ZENIBA_EXC_VALUE, 42);
    CHECK(ZENIBA_ERROR_CLASS(detail) == ZENIBA_EXC_VALUE && ZENIBA_ERROR_LINE(detail) == 42);
    CHECK(ZENIBA_ERROR_LINE(ZENIBA_ERROR(1, 0x7fffffff)) == 0xffffff);
    CHECK(ack(&fe, ZENIBA_STATUS_RAISED, detail) == ZENIBA_OK);
    CHECK(ack(&we, ZENIBA_STATUS_CONTINUE, 0) == ZENIBA_OK);
    // The raise leaves the foreground stopping until its Stop is answered.
    CHECK(zeniba_sv_phase(ZENIBA_SLOT_FOREGROUND) == ZENIBA_PHASE_STOPPING);
    CHECK(zeniba_sv_phase(ZENIBA_SLOT_WORKER) == ZENIBA_PHASE_RUNNING);
    zeniba_command_t fs = next(ZENIBA_SLOT_FOREGROUND);
    CHECK(fs.kind == ZENIBA_COMMAND_STOP && fs.generation == fg && fs.arg == 0);
    CHECK(zeniba_sv_phase(ZENIBA_SLOT_FOREGROUND) == ZENIBA_PHASE_STOPPING);
    CHECK(ack(&fs, ZENIBA_STATUS_CONTINUE, 0) == ZENIBA_OK);
    CHECK(zeniba_sv_occupant(ZENIBA_SLOT_FOREGROUND) == 0);
    CHECK(zeniba_sv_phase(ZENIBA_SLOT_FOREGROUND) == ZENIBA_PHASE_FREE);
    CHECK(zeniba_sv_phase(7) == ZENIBA_ERR_ARGUMENT);
    CHECK(zeniba_sv_occupant(ZENIBA_SLOT_WORKER) == worker);

    zeniba_notice_t n;
    int started = 0, stopped = 0;
    while (zeniba_sv_take_notice(&n) == 1) {
        if (n.kind == ZENIBA_NOTICE_STARTED) {
            started++;
        } else if (n.kind == ZENIBA_NOTICE_STOPPED) {
            stopped++;
            CHECK(n.slot == ZENIBA_SLOT_FOREGROUND && n.generation == fg);
            CHECK(n.reason == ZENIBA_REASON_RAISED && n.detail == detail);
        }
    }
    CHECK(started == 2 && stopped == 1);
    CHECK(zeniba_sv_notices_dropped() == 0);

    // The worker keeps going; the old foreground generation is stale.
    CHECK(zeniba_sv_post_event(ZENIBA_SLOT_FOREGROUND, fg, 1, 0) == ZENIBA_ERR_STALE);
    CHECK(zeniba_sv_post_event(ZENIBA_SLOT_WORKER, worker, 1, 12) == ZENIBA_OK);
    zeniba_command_t we2 = next(ZENIBA_SLOT_WORKER);
    CHECK(we2.arg == 12);
    CHECK(ack(&we2, ZENIBA_STATUS_EXIT, 0) == ZENIBA_OK);
    zeniba_command_t ws = next(ZENIBA_SLOT_WORKER);
    CHECK(ws.kind == ZENIBA_COMMAND_STOP);
    CHECK(ack(&ws, ZENIBA_STATUS_RAISED, 1) == ZENIBA_ERR_MALFORMED);
    CHECK(ack(&ws, ZENIBA_STATUS_CONTINUE, 0) == ZENIBA_OK);
    CHECK(zeniba_sv_launch_foreground(1, &fg) == ZENIBA_OK && fg == 2);
    CHECK(zeniba_sv_next_command(7, &none) == ZENIBA_ERR_ARGUMENT);
    CHECK(zeniba_sv_stop(ZENIBA_REQUESTER_SYSTEM, 0, ZENIBA_SLOT_FOREGROUND, 0) == ZENIBA_ERR_ARGUMENT);

    // P08: Home pressed during a foreground callback is reported once, after
    // the callback's acknowledgement, with the held foreground's generation.
    zeniba_command_t fl2 = next(ZENIBA_SLOT_FOREGROUND);
    CHECK(fl2.kind == ZENIBA_COMMAND_LAUNCH && fl2.generation == fg);
    uint32_t held = 77;
    CHECK(zeniba_sv_take_home(&held) == 0 && held == 77);
    zeniba_sv_press_home();
    CHECK(zeniba_sv_take_home(&held) == 0 && held == 77);
    CHECK(ack(&fl2, ZENIBA_STATUS_CONTINUE, 0) == ZENIBA_OK);
    CHECK(zeniba_sv_next_command(ZENIBA_SLOT_FOREGROUND, &none) == 0);
    CHECK(zeniba_sv_take_home(&held) == 1 && held == fg);
    CHECK(zeniba_sv_take_home(&held) == 0);
    CHECK(zeniba_sv_phase(ZENIBA_SLOT_FOREGROUND) == ZENIBA_PHASE_HELD);

    // U01 shell seams: owner and queued from the instance data, and resume
    // releasing the hold with the held events intact.
    CHECK(zeniba_sv_owner(ZENIBA_SLOT_FOREGROUND) == 0 && zeniba_sv_owner(ZENIBA_SLOT_WORKER) == 0);
    CHECK(zeniba_sv_owner(7) == 0 && zeniba_sv_queued(7) == ZENIBA_ERR_ARGUMENT);
    CHECK(zeniba_sv_queued(ZENIBA_SLOT_WORKER) == 0);
    CHECK(zeniba_sv_post_event(ZENIBA_SLOT_FOREGROUND, fg, 1, 20) == ZENIBA_OK);
    CHECK(zeniba_sv_post_event(ZENIBA_SLOT_FOREGROUND, fg, 1, 21) == ZENIBA_OK);
    CHECK(zeniba_sv_queued(ZENIBA_SLOT_FOREGROUND) == 2);
    CHECK(zeniba_sv_next_command(ZENIBA_SLOT_FOREGROUND, &none) == 0);
    CHECK(zeniba_sv_resume_foreground() == 1);
    CHECK(zeniba_sv_phase(ZENIBA_SLOT_FOREGROUND) == ZENIBA_PHASE_RUNNING);
    zeniba_command_t fr = next(ZENIBA_SLOT_FOREGROUND);
    CHECK(fr.kind == ZENIBA_COMMAND_EVENT && fr.arg == 20);
    CHECK(zeniba_sv_queued(ZENIBA_SLOT_FOREGROUND) == 1);
    CHECK(ack(&fr, ZENIBA_STATUS_CONTINUE, 0) == ZENIBA_OK);
    uint32_t owned = 0;
    CHECK(zeniba_sv_spawn_worker(ZENIBA_SLOT_FOREGROUND, fg, 3, &owned) == ZENIBA_OK && owned != 0);
    CHECK(zeniba_sv_owner(ZENIBA_SLOT_WORKER) == fg);
    zeniba_command_t ol = next(ZENIBA_SLOT_WORKER);
    CHECK(ol.kind == ZENIBA_COMMAND_LAUNCH && ol.arg == 3);
    CHECK(ack(&ol, ZENIBA_STATUS_CONTINUE, 0) == ZENIBA_OK);
    CHECK(zeniba_sv_owner(ZENIBA_SLOT_WORKER) == fg);
    // The owner stops: its queue is dropped and the owned worker stops too.
    CHECK(zeniba_sv_stop(ZENIBA_REQUESTER_SYSTEM, 0, ZENIBA_SLOT_FOREGROUND, fg) == ZENIBA_OK);
    CHECK(zeniba_sv_queued(ZENIBA_SLOT_FOREGROUND) == 0);
    CHECK(zeniba_sv_resume_foreground() == 0);
    zeniba_command_t os = next(ZENIBA_SLOT_FOREGROUND);
    CHECK(os.kind == ZENIBA_COMMAND_STOP && ack(&os, ZENIBA_STATUS_CONTINUE, 0) == ZENIBA_OK);
    zeniba_command_t ws2 = next(ZENIBA_SLOT_WORKER);
    CHECK(ws2.kind == ZENIBA_COMMAND_STOP && ack(&ws2, ZENIBA_STATUS_CONTINUE, 0) == ZENIBA_OK);
    CHECK(zeniba_sv_owner(ZENIBA_SLOT_WORKER) == 0 && zeniba_sv_occupant(ZENIBA_SLOT_WORKER) == 0);

    // Reset discards everything, as at a VM soft reset.
    zeniba_sv_reset();
    CHECK(zeniba_sv_occupant(ZENIBA_SLOT_FOREGROUND) == 0);
    CHECK(zeniba_sv_take_notice(&n) == 0);

    if (failures) {
        fprintf(stderr, "host_supervisor: %d failures\n", failures);
        return 1;
    }
    printf("host_supervisor: ok\n");
    return 0;
}
