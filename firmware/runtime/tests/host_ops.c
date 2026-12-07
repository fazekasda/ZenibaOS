// SPDX-License-Identifier: Apache-2.0
//
// Host test of zeniba_ops.c against the host build of the Rust supervisor.
// It plays core 0's posting loop and both dispatchers by hand, the way
// zeniba_runtime.c drives them, and checks that no completion of a stopped
// or cancelled operation reaches guest code, in particular not the instance
// that reuses the slot.

#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "zeniba_ops.h"
#include "zeniba_supervisor.h"

static int failures;

#define CHECK(cond) do { \
        if (!(cond)) { \
            fprintf(stderr, "%s:%d: check failed: %s\n", __FILE__, __LINE__, #cond); \
            failures++; \
        } \
} while (0)

static uint32_t locked;
static uint32_t now_us;

uint32_t zo_port_lock(void) {
    CHECK(locked == 0);
    locked++;
    return 7;
}

void zo_port_unlock(uint32_t state) {
    CHECK(state == 7 && locked == 1);
    locked--;
}

// Native cancellations seen by the hook, which runs without the lock.
#define MAX_CANCELLED 64
static uint32_t cancelled[MAX_CANCELLED];
static uint32_t n_cancelled;
// When set, the hook also tries what a native service might do from it:
// open a new operation and complete the handle it is told about.
static bool hook_probe;
static int probe_open_rc, probe_signal_rc;
static uint32_t probes;

static void on_cancel(uint32_t handle, uint8_t kind, void *ctx) {
    CHECK(locked == 0);
    CHECK(ctx == &n_cancelled);
    CHECK(kind == ZO_KIND_TIMER || ZO_KIND_SIGNALLED(kind));
    CHECK(n_cancelled < MAX_CANCELLED);
    if (n_cancelled < MAX_CANCELLED) {
        cancelled[n_cancelled++] = handle;
    }
    if (hook_probe) {
        uint32_t h = 0;
        probe_open_rc = zo_open(ZO_HANDLE_SLOT(handle), 99, ZO_KIND_NATIVE, &h);
        probe_signal_rc = zo_signal(handle);
        probes++;
    }
}

// How often the hook was told about `handle` since n_cancelled was zeroed.
static uint32_t times_cancelled(uint32_t handle) {
    uint32_t n = 0;
    for (uint32_t i = 0; i < n_cancelled; ++i) {
        n += cancelled[i] == handle;
    }
    return n;
}

// Guest callbacks run per slot, as the dispatcher would run them.
static uint32_t guest_calls[2];
static uint32_t guest_last[2];

static zeniba_command_t next(uint8_t slot) {
    zeniba_command_t cmd;
    memset(&cmd, 0, sizeof(cmd));
    CHECK(zeniba_sv_next_command(slot, &cmd) == 1);
    return cmd;
}

static void ack(const zeniba_command_t *cmd) {
    zeniba_ack_t a = {
        .kind = cmd->kind, .slot = cmd->slot, .generation = cmd->generation, .seq = cmd->seq,
    };
    CHECK(zeniba_sv_acknowledge(&a) == ZENIBA_OK);
}

// What run() does every iteration: post every ready operation, per slot, and
// stop at a slot's first refused post so the other slot still gets its turn.
static uint32_t post_ready(void) {
    uint32_t posted = 0;
    for (uint8_t slot = 0; slot < ZO_SLOTS; ++slot) {
        uint32_t generation, handle;
        while (zo_next_ready(slot, now_us, &generation, &handle)) {
            int32_t rc = zeniba_sv_post_event(slot, generation, ZENIBA_EVENT_OPERATION, handle);
            if (rc != ZENIBA_OK) {
                zo_unpost(handle);
                break;
            }
            posted++;
        }
    }
    return posted;
}

// What a dispatcher does with one command.
static void dispatch_one(uint8_t slot) {
    zeniba_command_t cmd = next(slot);
    if (cmd.kind == ZENIBA_COMMAND_EVENT && cmd.event_kind == ZENIBA_EVENT_OPERATION) {
        uint8_t kind = 0;
        if (zo_deliver(cmd.arg, slot, cmd.generation, now_us, &kind) == ZO_OK) {
            guest_calls[slot]++;
            guest_last[slot] = cmd.arg;
        }
    } else if (cmd.kind == ZENIBA_COMMAND_STOP) {
        zo_stop_slot(slot);
    }
    ack(&cmd);
}

static void launch(uint8_t slot, uint32_t *generation) {
    if (slot == ZENIBA_SLOT_FOREGROUND) {
        int32_t rc = zeniba_sv_launch_foreground(1, generation);
        CHECK(rc == ZENIBA_OK);
    } else {
        CHECK(zeniba_sv_spawn_worker(ZENIBA_REQUESTER_SYSTEM, 0, 2, generation) == ZENIBA_OK);
    }
    zeniba_command_t l = next(slot);
    CHECK(l.kind == ZENIBA_COMMAND_LAUNCH);
    ack(&l);
}

static void stop(uint8_t slot, uint32_t generation) {
    CHECK(zeniba_sv_stop(ZENIBA_REQUESTER_SYSTEM, 0, slot, generation) == ZENIBA_OK);
    dispatch_one(slot);
    CHECK(zeniba_sv_occupant(slot) == 0);
}

static void test_handles(void) {
    zo_reset();
    uint32_t a = 0, b = 0;
    CHECK(zo_open(0, 1, ZO_KIND_TIMER, &a) == ZO_OK && a != 0);
    CHECK(ZO_HANDLE_SLOT(a) == 0 && ZO_HANDLE_INDEX(a) == 0);
    CHECK(zo_open(1, 1, ZO_KIND_NATIVE, &b) == ZO_OK && ZO_HANDLE_SLOT(b) == 1);
    CHECK(zo_open(2, 1, ZO_KIND_TIMER, &b) == ZO_ARGUMENT);
    CHECK(zo_open(0, 0, ZO_KIND_TIMER, &b) == ZO_ARGUMENT);
    CHECK(zo_open(0, 1, 9, &b) == ZO_ARGUMENT);
    CHECK(zo_live(a, 0, 1) && !zo_live(a, 0, 2) && !zo_live(a, 1, 1));
    // Arming a native operation or another generation's timer fails.
    CHECK(zo_arm(b, 1, 0, 0, 0) == ZO_ARGUMENT);
    CHECK(zo_arm(a, 2, 0, 0, 0) == ZO_STALE);
    // Closing another slot's handle is refused; the owner may close it.
    CHECK(zo_close(a, 1, 1) == ZO_STALE);
    CHECK(zo_close(a, 0, 1) == ZO_OK);
    CHECK(!zo_live(a, 0, 1));
    CHECK(zo_close(a, 0, 1) == ZO_STALE);
    // The entry is reused with a new sequence, so the old handle stays dead.
    uint32_t c = 0;
    CHECK(zo_open(0, 1, ZO_KIND_TIMER, &c) == ZO_OK);
    CHECK(ZO_HANDLE_INDEX(c) == ZO_HANDLE_INDEX(a) && c != a);
    CHECK(!zo_live(a, 0, 1) && zo_live(c, 0, 1));
    // The table is bounded per slot.
    uint32_t h;
    for (int i = 1; i < ZO_PER_SLOT; ++i) {
        CHECK(zo_open(0, 1, ZO_KIND_TIMER, &h) == ZO_OK);
    }
    CHECK(zo_open(0, 1, ZO_KIND_TIMER, &h) == ZO_FULL);
    CHECK(zo_count(0) == ZO_PER_SLOT && zo_count(1) == 1);
    CHECK(zo_stats().full == 1);
    // Malformed handles never match.
    CHECK(!zo_live(0, 0, 1) && !zo_live(0xffffffffu, 0, 1));
    CHECK(zo_signal(0) == ZO_STALE);
    // A reset makes every handle stale.
    // and reaches the hook for each live one.
    n_cancelled = 0;
    zo_reset();
    CHECK(!zo_live(c, 0, 1) && zo_count(0) == 0);
    CHECK(n_cancelled == ZO_PER_SLOT + 1 && times_cancelled(c) == 1 && zo_stats().cancelled == 0);
    CHECK(locked == 0);
}

static void test_timers(void) {
    zo_reset();
    zeniba_sv_reset();
    now_us = 1000;
    uint32_t fg = 0;
    launch(ZENIBA_SLOT_FOREGROUND, &fg);
    uint32_t once = 0, tick = 0;
    CHECK(zo_open(0, fg, ZO_KIND_TIMER, &once) == ZO_OK);
    CHECK(zo_open(0, fg, ZO_KIND_TIMER, &tick) == ZO_OK);
    CHECK(zo_arm(once, fg, now_us, 500, 0) == ZO_OK);
    CHECK(zo_arm(tick, fg, now_us, 100, 100) == ZO_OK);
    CHECK(post_ready() == 0);
    now_us += 100;
    CHECK(post_ready() == 1);
    // Already posted: no second event until it is delivered.
    now_us += 300;
    CHECK(post_ready() == 0);
    dispatch_one(0);
    CHECK(guest_calls[0] == 1 && guest_last[0] == tick);
    // Delivered at 1400 for the 1100 tick; 1200 and 1300 coalesce.
    CHECK(zo_stats().coalesced == 1);
    now_us += 99;
    CHECK(post_ready() == 0);
    now_us += 100;
    CHECK(post_ready() == 2);
    dispatch_one(0);
    dispatch_one(0);
    CHECK(guest_calls[0] == 3);
    // The one-shot timer is gone after its delivery.
    CHECK(!zo_live(once, 0, fg) && zo_live(tick, 0, fg));
    CHECK(zo_count(0) == 1);

    // A completion already queued when the guest cancels the timer is
    // dropped at delivery: the event is in the supervisor's queue, but the
    // handle is no longer live.
    now_us += 100;
    CHECK(post_ready() == 1);
    CHECK(zo_close(tick, 0, fg) == ZO_OK);
    uint32_t before = zo_stats().stale;
    dispatch_one(0);
    CHECK(guest_calls[0] == 3);
    CHECK(zo_stats().stale == before + 1);

    // A forged or replayed event is dropped too.
    CHECK(zeniba_sv_post_event(0, fg, ZENIBA_EVENT_OPERATION, once) == ZENIBA_OK);
    dispatch_one(0);
    CHECK(guest_calls[0] == 3 && zo_stats().stale == before + 2);
    CHECK(locked == 0);
}

// The same timer posting must not stall when the event queue is full, and
// must retry once there is room.
static void test_full_queue(void) {
    zo_reset();
    zeniba_sv_reset();
    memset(guest_calls, 0, sizeof(guest_calls));
    now_us = 0;
    uint32_t fg = 0, worker = 0;
    launch(ZENIBA_SLOT_FOREGROUND, &fg);
    launch(ZENIBA_SLOT_WORKER, &worker);
    for (int i = 0; i < 8; ++i) {
        CHECK(zeniba_sv_post_event(0, fg, 1, (uint32_t)i) == ZENIBA_OK);
    }
    uint32_t t = 0, w = 0;
    CHECK(zo_open(0, fg, ZO_KIND_TIMER, &t) == ZO_OK);
    CHECK(zo_arm(t, fg, now_us, 0, 0) == ZO_OK);
    CHECK(zo_open(1, worker, ZO_KIND_TIMER, &w) == ZO_OK);
    CHECK(zo_arm(w, worker, now_us, 0, 0) == ZO_OK);
    // The foreground's full queue does not hold up the worker's timer.
    CHECK(post_ready() == 1);
    dispatch_one(1);
    CHECK(guest_calls[1] == 1 && guest_last[1] == w);
    CHECK(post_ready() == 0);
    dispatch_one(0);
    CHECK(post_ready() == 1);
    for (int i = 0; i < 8; ++i) {
        dispatch_one(0);
    }
    CHECK(guest_calls[0] == 1 && guest_last[0] == t);
    CHECK(zo_count(0) == 0);
}

// Stop cancels everything the instance had outstanding, the cancel hook sees
// each handle, and nothing of the old instance reaches its replacement: not a
// completion signalled after the stop, not one queued before it, and not a
// post with the old generation.
static void test_stop_and_reuse(void) {
    zo_reset();
    zeniba_sv_reset();
    memset(guest_calls, 0, sizeof(guest_calls));
    n_cancelled = 0;
    now_us = 0;
    uint32_t fg = 0, worker = 0;
    launch(ZENIBA_SLOT_FOREGROUND, &fg);
    launch(ZENIBA_SLOT_WORKER, &worker);
    uint32_t fg_timer = 0, fg_native = 0, w_timer = 0, w_native = 0;
    CHECK(zo_open(0, fg, ZO_KIND_TIMER, &fg_timer) == ZO_OK);
    CHECK(zo_open(0, fg, ZO_KIND_NATIVE, &fg_native) == ZO_OK);
    CHECK(zo_open(1, worker, ZO_KIND_TIMER, &w_timer) == ZO_OK);
    CHECK(zo_open(1, worker, ZO_KIND_NATIVE, &w_native) == ZO_OK);
    CHECK(zo_arm(fg_timer, fg, now_us, 10, 10) == ZO_OK);
    CHECK(zo_arm(w_timer, worker, now_us, 10, 10) == ZO_OK);
    now_us = 10;
    CHECK(zo_signal(fg_native) == ZO_OK);
    CHECK(post_ready() == 3);
    // The foreground is replaced with both its completions queued.
    uint32_t replaced = 0;
    CHECK(zeniba_sv_launch_foreground(1, &replaced) == ZENIBA_QUEUED);
    dispatch_one(0);
    CHECK(n_cancelled == 2);
    CHECK(cancelled[0] == fg_timer && cancelled[1] == fg_native);
    CHECK(zo_count(0) == 0 && zo_count(1) == 2);
    uint32_t fg2 = zeniba_sv_occupant(0);
    CHECK(fg2 == fg + 1);
    zeniba_command_t l = next(0);
    CHECK(l.kind == ZENIBA_COMMAND_LAUNCH && l.generation == fg2);
    ack(&l);
    // The new instance opens an operation in the same table entry.
    uint32_t fg2_timer = 0;
    CHECK(zo_open(0, fg2, ZO_KIND_TIMER, &fg2_timer) == ZO_OK);
    CHECK(ZO_HANDLE_INDEX(fg2_timer) == ZO_HANDLE_INDEX(fg_timer) && fg2_timer != fg_timer);
    // The old native service completes late: detached, nothing posted.
    CHECK(zo_signal(fg_native) == ZO_STALE);
    CHECK(zo_stats().signals_stale == 1);
    // A completion posted with the old generation is refused by the
    // supervisor, and one forged with the new generation by the table.
    CHECK(zeniba_sv_post_event(0, fg, ZENIBA_EVENT_OPERATION, fg_timer) == ZENIBA_ERR_STALE);
    CHECK(zeniba_sv_post_event(0, fg2, ZENIBA_EVENT_OPERATION, fg_timer) == ZENIBA_OK);
    dispatch_one(0);
    CHECK(guest_calls[0] == 0);
    CHECK(post_ready() == 0);
    // The worker's operations were untouched and keep completing.
    dispatch_one(1);
    CHECK(guest_calls[1] == 1 && guest_last[1] == w_timer);
    CHECK(zo_signal(w_native) == ZO_OK);
    now_us = 20;
    CHECK(post_ready() == 2);
    dispatch_one(1);
    dispatch_one(1);
    CHECK(guest_calls[1] == 3);
    // Stopping the worker cancels its two.
    stop(1, worker);
    CHECK(n_cancelled == 4 && zo_count(1) == 0);
    CHECK(zo_stats().cancelled == 4);
    stop(0, fg2);
    CHECK(zo_count(0) == 0);
    CHECK(locked == 0);
}

// The end of a VM (soft reset) and the next init(). zo_shutdown() runs where
// zeniba_soft_reset_begin() and mp_thread_deinit() call it: every live
// operation reaches the hook once, with the lock released, the table closes,
// and nothing of the old VM can complete, deliver or reopen until init()'s
// zo_reset(). Then the new VM's handles never match the old ones.
static void test_vm_teardown(void) {
    zo_reset();
    zeniba_sv_reset();
    memset(guest_calls, 0, sizeof(guest_calls));
    n_cancelled = 0;
    now_us = 0;
    uint32_t fg = 0, worker = 0;
    launch(ZENIBA_SLOT_FOREGROUND, &fg);
    launch(ZENIBA_SLOT_WORKER, &worker);
    uint32_t fg_timer = 0, fg_native = 0, w_timer = 0, w_native = 0;
    CHECK(zo_open(0, fg, ZO_KIND_TIMER, &fg_timer) == ZO_OK);
    CHECK(zo_open(0, fg, ZO_KIND_NATIVE, &fg_native) == ZO_OK);
    CHECK(zo_open(1, worker, ZO_KIND_TIMER, &w_timer) == ZO_OK);
    CHECK(zo_open(1, worker, ZO_KIND_NATIVE, &w_native) == ZO_OK);
    CHECK(zo_arm(fg_timer, fg, now_us, 10, 10) == ZO_OK);
    CHECK(zo_arm(w_timer, worker, now_us, 10, 0) == ZO_OK);
    now_us = 10;
    CHECK(zo_signal(fg_native) == ZO_OK);
    // Three completions are queued when the VM ends.
    CHECK(post_ready() == 3);
    uint32_t cancelled_before = zo_stats().cancelled;
    // zeniba_soft_reset_begin(): the hook hears about each live handle once
    // and may call back into the table without deadlock. It can neither
    // open a new operation nor complete the cancelled one.
    hook_probe = true;
    probes = 0;
    CHECK(zo_shutdown() == 4);
    hook_probe = false;
    CHECK(n_cancelled == 4 && probes == 4);
    CHECK(times_cancelled(fg_timer) == 1 && times_cancelled(fg_native) == 1);
    CHECK(times_cancelled(w_timer) == 1 && times_cancelled(w_native) == 1);
    CHECK(probe_open_rc == ZO_CLOSED && probe_signal_rc == ZO_STALE);
    CHECK(zo_stats().cancelled == cancelled_before + 4);
    CHECK(!zo_accepting() && zo_count(0) == 0 && zo_count(1) == 0);
    // A native completion racing the reset, and late Python of the old VM
    // (a callback run by mp_usbd_deinit()) trying to open an operation.
    uint32_t stale_before = zo_stats().signals_stale;
    CHECK(zo_signal(w_native) == ZO_STALE && zo_signal(fg_native) == ZO_STALE);
    CHECK(zo_stats().signals_stale == stale_before + 2);
    uint32_t h = 0;
    CHECK(zo_open(0, fg, ZO_KIND_TIMER, &h) == ZO_CLOSED);
    CHECK(zo_open(1, worker, ZO_KIND_NATIVE, &h) == ZO_CLOSED);
    CHECK(zo_arm(fg_timer, fg, now_us, 0, 0) == ZO_STALE);
    CHECK(zo_close(w_native, 1, worker) == ZO_STALE);
    // Nothing is ready any more, and what was already queued is dropped.
    now_us = 1000;
    CHECK(post_ready() == 0);
    dispatch_one(0);
    dispatch_one(0);
    dispatch_one(1);
    CHECK(guest_calls[0] == 0 && guest_calls[1] == 0);
    // mp_thread_deinit() and zeniba_vm_ready() call it again: nothing is
    // cancelled twice and the table stays closed.
    CHECK(zo_shutdown() == 0 && zo_shutdown() == 0);
    CHECK(n_cancelled == 4 && !zo_accepting());
    // The next VM's init(): nothing live, so the hook stays quiet, and the
    // table opens with every old handle stale.
    zo_reset();
    zeniba_sv_reset();
    CHECK(n_cancelled == 4 && zo_accepting());
    uint32_t fg2 = 0;
    launch(ZENIBA_SLOT_FOREGROUND, &fg2);
    uint32_t fg2_native = 0;
    CHECK(zo_open(0, fg2, ZO_KIND_NATIVE, &fg2_native) == ZO_OK);
    CHECK(ZO_HANDLE_INDEX(fg2_native) == ZO_HANDLE_INDEX(fg_timer) && fg2_native != fg_timer);
    CHECK(!zo_live(fg_timer, 0, fg2) && !zo_live(fg_native, 0, fg2));
    // An old native service completing late, and an old handle forged with
    // the new generation, reach nothing.
    CHECK(zo_signal(fg_native) == ZO_STALE && zo_signal(fg_timer) == ZO_STALE);
    CHECK(zeniba_sv_post_event(0, fg2, ZENIBA_EVENT_OPERATION, fg_native) == ZENIBA_OK);
    dispatch_one(0);
    CHECK(guest_calls[0] == 0);
    // The new operation still works.
    CHECK(zo_signal(fg2_native) == ZO_OK);
    CHECK(post_ready() == 1);
    dispatch_one(0);
    CHECK(guest_calls[0] == 1 && guest_last[0] == fg2_native);
    // init() again without a soft reset: the live operation reaches the
    // hook once, then the table is open and empty.
    zo_reset();
    CHECK(n_cancelled == 5 && times_cancelled(fg2_native) == 1);
    CHECK(zo_accepting() && zo_count(0) == 0);
    CHECK(locked == 0);
}

int main(void) {
    // The table is closed until the first init().
    uint32_t h = 0;
    CHECK(!zo_accepting());
    CHECK(zo_open(0, 1, ZO_KIND_TIMER, &h) == ZO_CLOSED);
    CHECK(zo_shutdown() == 0);
    // Registered once, as a native service would at boot. zo_reset() in
    // each test keeps it.
    zo_set_cancel_hook(on_cancel, &n_cancelled);
    test_handles();
    test_timers();
    test_full_queue();
    test_stop_and_reuse();
    test_vm_teardown();
    if (failures) {
        fprintf(stderr, "host_ops: %d failures\n", failures);
        return 1;
    }
    printf("host_ops: ok\n");
    return 0;
}
