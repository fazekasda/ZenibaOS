// SPDX-License-Identifier: Apache-2.0
//
// Host test of zeniba_ipc.c with zeniba_ops.c and the host build of the
// Rust supervisor. It plays core 0's loop (zi_poll, then posting ready
// operations) and both dispatchers the way zeniba_runtime.c drives them:
// an IPC operation event is delivered through zi_take_request() or
// zi_take_result(), and a Stop runs zi_stop_slot() before zo_stop_slot().
//
// One lock counter guards both tables, so any call from the IPC table into
// the operation table while it holds its lock fails a check.

#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "zeniba_ipc.h"
#include "zeniba_ops.h"
#include "zeniba_supervisor.h"

static int failures;

#define CHECK(cond) do { \
        if (!(cond)) { \
            fprintf(stderr, "%s:%d: check failed: %s\n", __FILE__, __LINE__, #cond); \
            failures++; \
        } \
} while (0)

#define FG ZENIBA_SLOT_FOREGROUND
#define WK ZENIBA_SLOT_WORKER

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

// Contention: when armed, the next acquisition of the IPC table's lock
// advances the clock by `contention_us`, as if the caller had waited that
// long for the other core. The clock is read only after the lock is held.
static uint32_t contention_us;
static bool contention_armed;
static uint32_t contention_fired;

uint32_t zi_port_lock(void) {
    uint32_t st = zo_port_lock();
    if (contention_armed) {
        contention_armed = false;
        now_us += contention_us;
        contention_fired++;
    }
    return st;
}

uint32_t zi_port_now_us(void) {
    CHECK(locked == 1);
    return now_us;
}

static void contend(uint32_t us) {
    contention_us = us;
    contention_armed = true;
}

void zi_port_unlock(uint32_t state) {
    zo_port_unlock(state);
}

bool zi_port_signal(uint32_t handle) {
    CHECK(locked == 0);
    return zo_signal(handle) == ZO_OK;
}

bool zi_port_live(uint32_t handle, uint8_t slot, uint32_t generation) {
    CHECK(locked == 0);
    return zo_live(handle, slot, generation);
}

bool zi_port_instance(uint8_t slot, uint32_t generation) {
    CHECK(locked == 0);
    return zeniba_sv_occupant(slot) == generation;
}

// What each slot's guest saw, as the binding would hand it to Python.
#define LOG 32
typedef struct {
    uint32_t n_requests;
    uint32_t rid[LOG];
    uint8_t first[LOG]; // first payload byte
    uint32_t len[LOG];
    uint32_t n_results;
    uint32_t handle[LOG];
    int status[LOG];
    uint8_t reply[LOG];
    uint32_t reply_len[LOG];
    uint32_t generation[LOG]; // instance that received the callback
} guest_t;

static guest_t guests[2];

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

// Posts ready operations without zi_poll(): what core 0 does between two
// deadline passes.
static void post_only(void) {
    for (uint8_t slot = 0; slot < ZO_SLOTS; ++slot) {
        uint32_t generation, handle;
        while (zo_next_ready(slot, now_us, &generation, &handle)) {
            if (zeniba_sv_post_event(slot, generation, ZENIBA_EVENT_OPERATION, handle) != ZENIBA_OK) {
                zo_unpost(handle);
                break;
            }
        }
    }
}

// One iteration of run(): expire deadlines, then post ready operations.
static void core0_pass(void) {
    zi_poll();
    post_only();
}

// One command on the slot's dispatcher, if it has one. Returns whether a
// command ran.
static bool dispatch_one(uint8_t slot) {
    zeniba_command_t cmd;
    memset(&cmd, 0, sizeof(cmd));
    if (zeniba_sv_next_command(slot, &cmd) != 1) {
        return false;
    }
    guest_t *g = &guests[slot];
    if (cmd.kind == ZENIBA_COMMAND_EVENT && cmd.event_kind == ZENIBA_EVENT_OPERATION) {
        uint8_t kind = 0;
        if (zo_deliver(cmd.arg, slot, cmd.generation, now_us, &kind) == ZO_OK) {
            uint8_t buf[ZI_MSG_MAX];
            uint32_t len = 0;
            if (kind == ZO_KIND_IPC_SERVICE) {
                uint32_t rid;
                if (zi_take_request(slot, cmd.generation, &rid, buf, &len) == ZI_OK && g->n_requests < LOG) {
                    g->rid[g->n_requests] = rid;
                    g->first[g->n_requests] = len ? buf[0] : 0;
                    g->len[g->n_requests] = len;
                    g->n_requests++;
                }
            } else if (kind == ZO_KIND_IPC_REQUEST) {
                int status = 99;
                int rc = zi_take_result(slot, cmd.generation, cmd.arg, &status, buf, &len);
                if (rc != ZI_PENDING) {
                    zo_close(cmd.arg, slot, cmd.generation);
                }
                if (rc == ZI_OK && g->n_results < LOG) {
                    uint32_t i = g->n_results++;
                    g->handle[i] = cmd.arg;
                    g->status[i] = status;
                    g->reply[i] = len ? buf[0] : 0;
                    g->reply_len[i] = len;
                    g->generation[i] = cmd.generation;
                }
            }
        }
    } else if (cmd.kind == ZENIBA_COMMAND_STOP) {
        zi_stop_slot(slot);
        zo_stop_slot(slot);
    }
    ack(&cmd);
    return true;
}

// Runs core 0 and both dispatchers until nothing moves.
static void settle(void) {
    for (int round = 0; round < 64; ++round) {
        core0_pass();
        bool moved = dispatch_one(FG);
        moved |= dispatch_one(WK);
        if (!moved) {
            return;
        }
    }
    CHECK(!"settle did not settle");
}

static uint32_t launch_fg(void) {
    uint32_t generation = 0;
    CHECK(zeniba_sv_launch_foreground(1, &generation) == ZENIBA_OK);
    zeniba_command_t l = next(FG);
    CHECK(l.kind == ZENIBA_COMMAND_LAUNCH);
    ack(&l);
    return generation;
}

static uint32_t launch_worker(void) {
    uint32_t generation = 0;
    CHECK(zeniba_sv_spawn_worker(ZENIBA_REQUESTER_SYSTEM, 0, 2, &generation) == ZENIBA_OK);
    zeniba_command_t l = next(WK);
    CHECK(l.kind == ZENIBA_COMMAND_LAUNCH);
    ack(&l);
    return generation;
}

static void stop(uint8_t slot, uint32_t generation) {
    CHECK(zeniba_sv_stop(ZENIBA_REQUESTER_SYSTEM, 0, slot, generation) == ZENIBA_OK);
    settle();
    CHECK(zeniba_sv_occupant(slot) == 0);
}

// register(name) as the binding does it: the service handle first.
static uint32_t serve(uint8_t slot, uint32_t generation, const char *name, int expect) {
    uint32_t handle = 0, token = 0;
    CHECK(zo_open(slot, generation, ZO_KIND_IPC_SERVICE, &handle) == ZO_OK);
    int rc = zi_register(slot, generation, name, (uint32_t)strlen(name), handle, &token);
    CHECK(rc == expect);
    if (rc != ZI_OK) {
        zo_close(handle, slot, generation);
        return 0;
    }
    return token;
}

// request() as the binding does it. Returns the client handle, or the
// negative result.
static int64_t request(uint8_t slot, uint32_t generation, uint32_t token, uint8_t first, uint32_t len,
    uint32_t timeout_ms) {
    uint8_t buf[ZI_MSG_MAX];
    memset(buf, first, sizeof(buf));
    uint32_t record;
    int rc = zi_reserve(slot, generation, token, &record);
    if (rc != ZI_OK) {
        return rc;
    }
    uint32_t handle;
    if (zo_open(slot, generation, ZO_KIND_IPC_REQUEST, &handle) != ZO_OK) {
        zi_release(record);
        return -100;
    }
    rc = zi_commit(record, handle, buf, len, now_us + timeout_ms * 1000u);
    if (rc != ZI_OK) {
        zo_close(handle, slot, generation);
        return rc;
    }
    return handle;
}

static int reply(uint8_t slot, uint32_t generation, uint32_t rid, uint8_t first, uint32_t len) {
    uint8_t buf[ZI_MSG_MAX];
    memset(buf, first, sizeof(buf));
    return zi_reply(slot, generation, rid, buf, len);
}

static void fresh(void) {
    zeniba_sv_reset();
    zo_reset();
    zi_reset();
    memset(guests, 0, sizeof(guests));
    now_us = 1000;
}

static uint32_t token_of(const char *name) {
    uint32_t token = 0;
    CHECK(zi_lookup(name, (uint32_t)strlen(name), &token) == ZI_OK);
    return token;
}

static void test_names(void) {
    fresh();
    uint32_t fg = launch_fg(), wk = launch_worker();
    CHECK(zi_name_valid("weather", 7));
    CHECK(zi_name_valid("a.b-c_9", 7));
    CHECK(!zi_name_valid("", 0));
    CHECK(!zi_name_valid("Weather", 7));
    CHECK(!zi_name_valid("9lives", 6));
    CHECK(!zi_name_valid("we ather", 8));
    CHECK(!zi_name_valid("abcdefghijklmnopq", 17));
    CHECK(zi_name_valid("abcdefghijklmnop", 16));
    uint32_t token = 0;
    CHECK(zi_lookup("weather", 7, &token) == ZI_MISSING);
    uint32_t t = serve(WK, wk, "weather", ZI_OK);
    CHECK(t != 0 && token_of("weather") == t);
    // Tokens and request IDs stay small ints on the badge.
    CHECK(t < 0x20000000u);
    // The name has one holder, and an instance one name.
    serve(FG, fg, "weather", ZI_BUSY);
    serve(WK, wk, "other", ZI_ARGUMENT);
    CHECK(serve(FG, fg, "clock", ZI_OK) != 0);
    // Unregister ends the registration and its handle can be closed.
    uint32_t handle = 0;
    CHECK(zi_unregister(WK, wk, &handle) == ZI_OK && handle != 0);
    CHECK(zi_unregister(WK, wk, &handle) == ZI_STALE);
    CHECK(zo_close(handle, WK, wk) == ZO_OK);
    CHECK(zi_lookup("weather", 7, &token) == ZI_MISSING);
    CHECK(zi_stats().missing == 0);
    CHECK(request(FG, fg, t, 1, 4, 100) == ZI_MISSING);
    CHECK(zi_stats().missing == 1);
    // A request by name counts its refusal, a lookup does not (HF9).
    CHECK(zi_target("weather", 7, &token) == ZI_MISSING);
    CHECK(zi_stats().missing == 2);
    CHECK(zi_target("clock", 5, &token) == ZI_OK && token == token_of("clock"));
    CHECK(zi_stats().missing == 2);
    CHECK(locked == 0);
}

static void test_round_trip(void) {
    fresh();
    uint32_t fg = launch_fg(), wk = launch_worker();
    uint32_t t = serve(WK, wk, "weather", ZI_OK);
    int64_t h1 = request(FG, fg, t, 0x11, 3, 1000);
    int64_t h2 = request(FG, fg, t, 0x22, ZI_MSG_MAX, 1000);
    CHECK(h1 > 0 && h2 > 0 && h1 != h2);
    CHECK(zi_count(FG) == 2);
    settle();
    // The worker took both, oldest first, through one signal and a re-signal.
    CHECK(guests[WK].n_requests == 2);
    CHECK(guests[WK].first[0] == 0x11 && guests[WK].len[0] == 3);
    CHECK(guests[WK].first[1] == 0x22 && guests[WK].len[1] == ZI_MSG_MAX);
    CHECK(guests[FG].n_results == 0);
    // Replies in the other order. Each reaches its own request once.
    CHECK(reply(WK, wk, guests[WK].rid[1], 0xb2, ZI_MSG_MAX) == ZI_OK);
    CHECK(reply(WK, wk, guests[WK].rid[1], 0xb3, 1) == ZI_STALE);
    CHECK(reply(WK, wk, guests[WK].rid[0], 0xa1, 7) == ZI_OK);
    settle();
    CHECK(guests[FG].n_results == 2);
    for (uint32_t i = 0; i < guests[FG].n_results; ++i) {
        CHECK(guests[FG].status[i] == ZI_OK);
        if (guests[FG].handle[i] == (uint32_t)h1) {
            CHECK(guests[FG].reply[i] == 0xa1 && guests[FG].reply_len[i] == 7);
        } else {
            CHECK(guests[FG].handle[i] == (uint32_t)h2);
            CHECK(guests[FG].reply[i] == 0xb2 && guests[FG].reply_len[i] == ZI_MSG_MAX);
        }
    }
    // Records and request handles are released.
    CHECK(zi_count(0xff) == 0 && zo_count(FG) == 0);
    // Oversize messages never enter the table.
    uint32_t record;
    CHECK(zi_reserve(FG, fg, t, &record) == ZI_OK);
    CHECK(zi_commit(record, 1, (const uint8_t *)"", ZI_MSG_MAX + 1, now_us) == ZI_ARGUMENT);
    zi_release(record);
    CHECK(zi_count(0xff) == 0);
    zi_stats_t s = zi_stats();
    CHECK(s.requests == 2 && s.taken == 2 && s.replies == 2 && s.results == 2 && s.stale_replies == 1);
    CHECK(s.bytes_max == ZI_MSG_MAX && s.queue_max == 2);
    CHECK(locked == 0);
}

static void test_limits(void) {
    fresh();
    uint32_t fg = launch_fg(), wk = launch_worker();
    uint32_t t = serve(WK, wk, "weather", ZI_OK);
    // Two from the foreground and two the worker sends itself fill the
    // queue. The foreground's third is refused BUSY, not LIMIT.
    CHECK(request(FG, fg, t, 1, 1, 1000) > 0);
    CHECK(request(FG, fg, t, 2, 1, 1000) > 0);
    CHECK(request(WK, wk, t, 3, 1, 1000) > 0);
    CHECK(request(WK, wk, t, 4, 1, 1000) > 0);
    CHECK(request(FG, fg, t, 5, 1, 1000) == ZI_BUSY);
    settle();
    CHECK(guests[WK].n_requests == 4);
    // Taken requests leave the queue but stay outstanding for their client.
    CHECK(request(FG, fg, t, 6, 1, 1000) > 0);
    CHECK(request(FG, fg, t, 7, 1, 1000) > 0);
    CHECK(zi_count(FG) == 4);
    CHECK(request(FG, fg, t, 8, 1, 1000) == ZI_LIMIT);
    // The worker can still reach its own service: the foreground's limit
    // does not use up its records.
    CHECK(zi_count(WK) == 2);
    CHECK(request(WK, wk, t, 9, 1, 1000) > 0);
    CHECK(request(WK, wk, t, 10, 1, 1000) > 0);
    CHECK(zi_count(0xff) == ZI_RECORDS);
    zi_stats_t s = zi_stats();
    CHECK(s.busy == 1 && s.limit == 1 && s.records_max == ZI_RECORDS);
    CHECK(locked == 0);
}

static void test_timeouts(void) {
    fresh();
    uint32_t fg = launch_fg(), wk = launch_worker();
    uint32_t t = serve(WK, wk, "weather", ZI_OK);
    // One times out while queued, one after the worker took it.
    int64_t queued = request(FG, fg, t, 1, 1, 50);
    settle();
    CHECK(guests[WK].n_requests == 1);
    uint32_t serving_rid = guests[WK].rid[0];
    // Taken; now a second one, not yet taken: block the worker by not
    // dispatching it.
    int64_t waiting = request(FG, fg, t, 2, 1, 50);
    CHECK(queued > 0 && waiting > 0);
    now_us += 49 * 1000;
    zi_poll();
    CHECK(zi_stats().timeouts == 0);
    now_us += 2 * 1000;
    // Only core 0 and the foreground run: the worker is busy.
    for (int i = 0; i < 4; ++i) {
        core0_pass();
        dispatch_one(FG);
    }
    CHECK(guests[FG].n_results == 2);
    CHECK(guests[FG].status[0] == ZI_TIMEOUT && guests[FG].status[1] == ZI_TIMEOUT);
    CHECK(guests[FG].reply_len[0] == 0);
    // The late reply and the late take reach nobody.
    CHECK(reply(WK, wk, serving_rid, 9, 1) == ZI_STALE);
    settle();
    CHECK(guests[WK].n_requests == 1);
    CHECK(guests[FG].n_results == 2);
    CHECK(zi_count(0xff) == 0);
    zi_stats_t s = zi_stats();
    CHECK(s.timeouts == 2 && s.stale_replies == 1);
    CHECK(locked == 0);
}

// Deadlines decided by take and reply alone, with no zi_poll() between the
// request and its deadline. `base` places the clock, so the windows also run
// across the 32-bit wrap of the microsecond timer.
static void deadline_windows(uint32_t base) {
    fresh();
    now_us = base;
    uint32_t fg = launch_fg(), wk = launch_worker();
    uint32_t t = serve(WK, wk, "weather", ZI_OK);
    // No zi_poll() anywhere below until the end.
    #define RUN_NO_POLL(slot) do { post_only(); dispatch_one(slot); } while (0)

    // Window 1: expiry before the server takes the request. One microsecond
    // before the deadline the server still gets it.
    int64_t early = request(FG, fg, t, 1, 1, 50);
    now_us += 50 * 1000 - 1;
    RUN_NO_POLL(WK);
    CHECK(guests[WK].n_requests == 1 && guests[WK].first[0] == 1);
    CHECK(reply(WK, wk, guests[WK].rid[0], 0x10, 1) == ZI_OK);
    RUN_NO_POLL(FG);
    CHECK(guests[FG].n_results == 1 && guests[FG].handle[0] == (uint32_t)early);
    CHECK(guests[FG].status[0] == ZI_OK);
    // At the deadline instant the take refuses it, ends it TIMEOUT and
    // hands the server the next live request instead.
    int64_t late = request(FG, fg, t, 2, 1, 50);
    int64_t live = request(FG, fg, t, 3, 1, 5000);
    now_us += 50 * 1000;
    RUN_NO_POLL(WK);
    CHECK(guests[WK].n_requests == 2 && guests[WK].first[1] == 3);
    RUN_NO_POLL(FG);
    CHECK(guests[FG].n_results == 2 && guests[FG].handle[1] == (uint32_t)late);
    CHECK(guests[FG].status[1] == ZI_TIMEOUT && guests[FG].reply_len[1] == 0);
    CHECK(zi_stats().timeouts == 1);
    CHECK(reply(WK, wk, guests[WK].rid[1], 0x30, 1) == ZI_OK);
    RUN_NO_POLL(FG);
    CHECK(guests[FG].n_results == 3 && guests[FG].handle[2] == (uint32_t)live && guests[FG].status[2] == ZI_OK);

    // Window 2: expiry after the take and before the reply. A reply one
    // microsecond early is accepted; one at the deadline ends the request
    // with TIMEOUT and is dropped.
    int64_t ok = request(FG, fg, t, 4, 1, 20);
    int64_t slow = request(FG, fg, t, 5, 1, 20);
    RUN_NO_POLL(WK);
    RUN_NO_POLL(WK);
    CHECK(guests[WK].n_requests == 4);
    now_us += 20 * 1000 - 1;
    CHECK(reply(WK, wk, guests[WK].rid[2], 0x40, 1) == ZI_OK);
    now_us += 1;
    CHECK(reply(WK, wk, guests[WK].rid[3], 0x50, 1) == ZI_TIMEOUT);
    CHECK(reply(WK, wk, guests[WK].rid[3], 0x51, 1) == ZI_STALE);
    RUN_NO_POLL(FG);
    RUN_NO_POLL(FG);
    CHECK(guests[FG].n_results == 5);
    CHECK(guests[FG].handle[3] == (uint32_t)ok && guests[FG].status[3] == ZI_OK && guests[FG].reply[3] == 0x40);
    CHECK(guests[FG].handle[4] == (uint32_t)slow && guests[FG].status[4] == ZI_TIMEOUT);
    CHECK(zi_stats().timeouts == 2);

    // A poll afterwards finds nothing left to end: each request ended once.
    now_us += 100 * 1000;
    settle();
    CHECK(guests[FG].n_results == 5);
    zi_stats_t s = zi_stats();
    CHECK(s.timeouts == 2 && s.results == 5 && s.replies == 3);
    CHECK(zi_count(0xff) == 0 && zo_count(FG) == 0);
    #undef RUN_NO_POLL
    CHECK(locked == 0);
}

// Each production path reads the clock after it holds the lock. The caller
// arrives one microsecond before the deadline and the lock is granted at
// the deadline: the decision must see the deadline.
static void deadline_contention(uint32_t base) {
    fresh();
    now_us = base;
    uint32_t fg = launch_fg(), wk = launch_worker();
    uint32_t t = serve(WK, wk, "weather", ZI_OK);

    // Take: the expired head of the queue ends TIMEOUT once and the server
    // gets the next live request, in FIFO order.
    int64_t a = request(FG, fg, t, 1, 1, 50);
    int64_t b = request(FG, fg, t, 2, 1, 5000);
    int64_t c = request(FG, fg, t, 3, 1, 5000);
    now_us += 50 * 1000 - 1;
    post_only();
    contend(1);
    dispatch_one(WK);
    CHECK(contention_fired == 1);
    CHECK(guests[WK].n_requests == 1 && guests[WK].first[0] == 2);
    post_only();
    dispatch_one(FG);
    CHECK(guests[FG].n_results == 1 && guests[FG].handle[0] == (uint32_t)a);
    CHECK(guests[FG].status[0] == ZI_TIMEOUT);
    CHECK(zi_stats().timeouts == 1);
    post_only();
    dispatch_one(WK);
    CHECK(guests[WK].n_requests == 2 && guests[WK].first[1] == 3);
    CHECK(reply(WK, wk, guests[WK].rid[0], 0x20, 1) == ZI_OK);
    CHECK(reply(WK, wk, guests[WK].rid[1], 0x30, 1) == ZI_OK);
    settle();
    CHECK(guests[FG].n_results == 3);
    CHECK(guests[FG].handle[1] == (uint32_t)b && guests[FG].reply[1] == 0x20);
    CHECK(guests[FG].handle[2] == (uint32_t)c && guests[FG].reply[2] == 0x30);

    // Reply: the reply arrives one microsecond early but gets the lock at
    // the deadline. It is dropped and the request ends TIMEOUT once.
    int64_t d = request(FG, fg, t, 4, 1, 50);
    post_only();
    dispatch_one(WK);
    CHECK(guests[WK].n_requests == 3);
    now_us += 50 * 1000 - 1;
    contend(1);
    CHECK(reply(WK, wk, guests[WK].rid[2], 0x40, 1) == ZI_TIMEOUT);
    CHECK(contention_fired == 2);
    CHECK(reply(WK, wk, guests[WK].rid[2], 0x41, 1) == ZI_STALE);
    settle();
    CHECK(guests[FG].n_results == 4 && guests[FG].handle[3] == (uint32_t)d);
    CHECK(guests[FG].status[3] == ZI_TIMEOUT && guests[FG].reply_len[3] == 0);
    CHECK(zi_stats().timeouts == 2);

    // Poll: core 0 starts its pass one microsecond early. A second poll
    // finds nothing left.
    int64_t e = request(FG, fg, t, 5, 1, 50);
    now_us += 50 * 1000 - 1;
    contend(1);
    zi_poll();
    CHECK(contention_fired == 3);
    CHECK(zi_stats().timeouts == 3);
    zi_poll();
    CHECK(zi_stats().timeouts == 3);
    settle();
    CHECK(guests[FG].n_results == 5 && guests[FG].handle[4] == (uint32_t)e);
    CHECK(guests[FG].status[4] == ZI_TIMEOUT);
    // The worker never saw the polled request, and nothing is left held.
    CHECK(guests[WK].n_requests == 3);
    zi_stats_t st = zi_stats();
    CHECK(st.timeouts == 3 && st.results == 5 && st.replies == 2);
    CHECK(zi_count(0xff) == 0 && zo_count(FG) == 0);
    CHECK(locked == 0);
    contention_fired = 0;
}

static void test_deadlines_without_poll(void) {
    deadline_contention(1000);
    // The same three races with every deadline past the timer's wrap.
    deadline_contention(0xffffffffu - 30 * 1000);
    deadline_windows(1000);
    // Requests made 30 ms before the timer wraps: every deadline lies past
    // the wrap, and the windows above cross it.
    deadline_windows(0xffffffffu - 30 * 1000);
    // The poll agrees with take and reply across the wrap: a deadline past
    // the wrap has not expired just before it, and has at it.
    fresh();
    now_us = 0xffffffffu - 10 * 1000;
    uint32_t fg = launch_fg(), wk = launch_worker();
    uint32_t t = serve(WK, wk, "weather", ZI_OK);
    CHECK(request(FG, fg, t, 1, 1, 20) > 0);
    now_us += 20 * 1000 - 1; // just below the deadline, already past the wrap
    zi_poll();
    CHECK(zi_stats().timeouts == 0);
    now_us += 1;
    zi_poll();
    zi_poll();
    CHECK(zi_stats().timeouts == 1);
    settle();
    CHECK(guests[FG].n_results == 1 && guests[FG].status[0] == ZI_TIMEOUT);
    CHECK(guests[WK].n_requests == 0);
}

// The worker serving a request stops. Every request it owes ends once with
// PEER_GONE, and a later worker under the same name starts a new session.
static void test_peer_stop_and_name_reuse(void) {
    fresh();
    uint32_t fg = launch_fg(), old = launch_worker();
    uint32_t t_old = serve(WK, old, "weather", ZI_OK);
    int64_t serving = request(FG, fg, t_old, 1, 1, 5000);
    settle();
    CHECK(guests[WK].n_requests == 1);
    uint32_t old_rid = guests[WK].rid[0];
    int64_t queued = request(FG, fg, t_old, 2, 1, 5000);
    CHECK(serving > 0 && queued > 0);

    stop(WK, old);
    CHECK(guests[FG].n_results == 2);
    for (uint32_t i = 0; i < 2; ++i) {
        CHECK(guests[FG].status[i] == ZI_PEER_GONE);
    }
    uint32_t token;
    CHECK(zi_lookup("weather", 7, &token) == ZI_MISSING);
    CHECK(request(FG, fg, t_old, 3, 1, 5000) == ZI_MISSING);

    // A new worker takes the same name.
    uint32_t fresh_wk = launch_worker();
    CHECK(fresh_wk != old);
    uint32_t t_new = serve(WK, fresh_wk, "weather", ZI_OK);
    CHECK(t_new != t_old && token_of("weather") == t_new);
    // The old token stays dead, the old rid reaches neither instance.
    CHECK(request(FG, fg, t_old, 4, 1, 5000) == ZI_MISSING);
    CHECK(reply(WK, old, old_rid, 5, 1) == ZI_STALE);
    CHECK(reply(WK, fresh_wk, old_rid, 5, 1) == ZI_STALE);
    int64_t h = request(FG, fg, t_new, 6, 1, 5000);
    settle();
    CHECK(guests[WK].n_requests == 2 && guests[WK].first[1] == 6);
    CHECK(guests[WK].rid[1] != old_rid);
    CHECK(reply(WK, fresh_wk, guests[WK].rid[1], 7, 1) == ZI_OK);
    settle();
    CHECK(guests[FG].n_results == 3);
    CHECK(guests[FG].handle[2] == (uint32_t)h && guests[FG].status[2] == ZI_OK && guests[FG].reply[2] == 7);
    // Nothing ever reached the new worker for the old session.
    CHECK(guests[WK].n_requests == 2);
    zi_stats_t s = zi_stats();
    CHECK(s.peer_gone == 2 && s.results == 3);
    CHECK(locked == 0);
}

// The client stops with requests outstanding. The server's replies are
// dropped and the replacement foreground hears nothing of them.
static void test_client_stop(void) {
    fresh();
    uint32_t fg = launch_fg(), wk = launch_worker();
    uint32_t t = serve(WK, wk, "weather", ZI_OK);
    CHECK(request(FG, fg, t, 1, 1, 5000) > 0);
    settle();
    CHECK(request(FG, fg, t, 2, 1, 5000) > 0);
    uint32_t rid = guests[WK].rid[0];
    // Replace the foreground.
    uint32_t next_gen = 0;
    CHECK(zeniba_sv_launch_foreground(1, &next_gen) == ZENIBA_QUEUED);
    settle();
    CHECK(zi_count(FG) == 0);
    uint32_t fg2 = zeniba_sv_occupant(FG);
    CHECK(fg2 != 0 && fg2 != fg);
    CHECK(reply(WK, wk, rid, 9, 1) == ZI_STALE);
    settle();
    // The queued one never reaches the worker either.
    CHECK(guests[WK].n_requests == 1);
    CHECK(guests[FG].n_results == 0);
    // The worker still serves the new foreground.
    CHECK(request(FG, fg2, t, 3, 1, 5000) > 0);
    settle();
    CHECK(reply(WK, wk, guests[WK].rid[1], 4, 1) == ZI_OK);
    settle();
    CHECK(guests[FG].n_results == 1 && guests[FG].generation[0] == fg2);
    CHECK(locked == 0);
}

// A paused (held) foreground keeps its endings in the records: at most
// ZI_PER_CLIENT, whatever happens to its event queue, and all of them reach
// it in order once it resumes.
static void test_paused_client(void) {
    fresh();
    uint32_t fg = launch_fg(), wk = launch_worker();
    uint32_t t = serve(WK, wk, "weather", ZI_OK);
    int64_t h[4];
    for (int i = 0; i < 4; ++i) {
        h[i] = request(FG, fg, t, (uint8_t)(i + 1), 1, 100);
        CHECK(h[i] > 0);
    }
    settle();
    CHECK(guests[WK].n_requests == 4);
    zeniba_sv_press_home();
    uint32_t held = 0;
    CHECK(zeniba_sv_take_home(&held) == 1 && held == fg);
    // Its event queue fills with app events while it is held.
    for (int i = 0; i < 8; ++i) {
        CHECK(zeniba_sv_post_event(FG, fg, 1, (uint32_t)i) == ZENIBA_OK);
    }
    CHECK(zeniba_sv_post_event(FG, fg, 1, 99) == ZENIBA_ERR_FULL);
    // Three replies and one timeout arrive while it is held.
    CHECK(reply(WK, wk, guests[WK].rid[0], 0xa0, 1) == ZI_OK);
    CHECK(reply(WK, wk, guests[WK].rid[1], 0xa1, 1) == ZI_OK);
    CHECK(reply(WK, wk, guests[WK].rid[2], 0xa2, 1) == ZI_OK);
    now_us += 200 * 1000;
    for (int i = 0; i < 16; ++i) {
        core0_pass();
        dispatch_one(WK);
        dispatch_one(FG);
    }
    CHECK(guests[FG].n_results == 0);
    // Still exactly its four records, and it can send no more.
    CHECK(zi_count(FG) == 4);
    CHECK(request(FG, fg, t, 9, 1, 100) == ZI_LIMIT);
    CHECK(zi_stats().timeouts == 1);
    // Resume: the eight app events run, then every ending is delivered.
    zeniba_sv_resume_foreground();
    settle();
    CHECK(guests[FG].n_results == 4);
    int ok = 0, timed_out = 0;
    for (uint32_t i = 0; i < guests[FG].n_results; ++i) {
        ok += guests[FG].status[i] == ZI_OK;
        timed_out += guests[FG].status[i] == ZI_TIMEOUT;
    }
    CHECK(ok == 3 && timed_out == 1);
    CHECK(zi_count(0xff) == 0);
    CHECK(locked == 0);
}

// Finding a worker by name gives the client no stop right over it.
static void test_discovery_grants_nothing(void) {
    fresh();
    uint32_t fg = launch_fg(), wk = launch_worker();
    serve(WK, wk, "weather", ZI_OK);
    token_of("weather");
    CHECK(zeniba_sv_stop(FG, fg, WK, wk) == ZENIBA_ERR_DENIED);
    CHECK(zeniba_sv_phase(WK) == ZENIBA_PHASE_RUNNING);
    // A worker the foreground spawned is still its own to stop.
    stop(WK, wk);
    uint32_t owned = 0;
    CHECK(zeniba_sv_spawn_worker(FG, fg, 2, &owned) == ZENIBA_OK);
    zeniba_command_t l = next(WK);
    ack(&l);
    serve(WK, owned, "weather", ZI_OK);
    CHECK(zeniba_sv_stop(FG, fg, WK, owned) == ZENIBA_OK);
    settle();
    CHECK(zeniba_sv_occupant(WK) == 0);
    uint32_t token;
    CHECK(zi_lookup("weather", 7, &token) == ZI_MISSING);
    CHECK(locked == 0);
}

// Cancelling, closing a handle directly (as _zeniba.cancel() would) and
// losing the service handle all release what they held.
static void test_cancel_and_lost_handles(void) {
    fresh();
    uint32_t fg = launch_fg(), wk = launch_worker();
    uint32_t t = serve(WK, wk, "weather", ZI_OK);
    int64_t a = request(FG, fg, t, 1, 1, 5000);
    int64_t b = request(FG, fg, t, 2, 1, 5000);
    settle();
    CHECK(guests[WK].n_requests == 2);
    // The binding's cancel(): record first, then the handle.
    CHECK(zi_cancel(FG, fg, (uint32_t)a));
    CHECK(!zi_cancel(FG, fg, (uint32_t)a));
    CHECK(zo_close((uint32_t)a, FG, fg) == ZO_OK);
    CHECK(reply(WK, wk, guests[WK].rid[0], 3, 1) == ZI_STALE);
    // Only the handle: zi_poll notices and frees the record.
    CHECK(zo_close((uint32_t)b, FG, fg) == ZO_OK);
    CHECK(zi_count(FG) == 1);
    core0_pass();
    CHECK(zi_count(FG) == 0);
    CHECK(reply(WK, wk, guests[WK].rid[1], 4, 1) == ZI_STALE);
    settle();
    CHECK(guests[FG].n_results == 0);
    // The worker's service handle is closed behind the table's back: the
    // registration goes and what it owed ends with PEER_GONE.
    int64_t c = request(FG, fg, t, 5, 1, 5000);
    CHECK(c > 0);
    CHECK(zo_cancel_slot(WK, NULL, NULL) == 1);
    settle();
    CHECK(guests[FG].n_results == 1 && guests[FG].status[0] == ZI_PEER_GONE);
    uint32_t token;
    CHECK(zi_lookup("weather", 7, &token) == ZI_MISSING);
    CHECK(zi_count(0xff) == 0);
    CHECK(locked == 0);
}

// A request handle that went stale before the reply: the record is freed
// at once instead of waiting for zi_poll.
static void test_reply_to_cancelled_handle(void) {
    fresh();
    uint32_t fg = launch_fg(), wk = launch_worker();
    uint32_t t = serve(WK, wk, "weather", ZI_OK);
    int64_t a = request(FG, fg, t, 1, 1, 5000);
    settle();
    CHECK(zo_close((uint32_t)a, FG, fg) == ZO_OK);
    CHECK(reply(WK, wk, guests[WK].rid[0], 2, 1) == ZI_OK);
    CHECK(zi_count(FG) == 0);
    CHECK(zi_stats().abandoned == 1);
    CHECK(locked == 0);
}

// Random interleaving of requests, replies, timeouts, cancels and stops.
// Invariants: no client holds more than ZI_PER_CLIENT records, no queue
// exceeds ZI_QUEUE_DEPTH, every delivered result belongs to the live
// instance that sent it, and every request ends at most once.
static uint32_t rng = 12345;
static uint32_t rnd(uint32_t n) {
    rng = rng * 1103515245u + 12345u;
    return (rng >> 16) % n;
}

static void test_random(void) {
    fresh();
    uint32_t fg = launch_fg(), wk = launch_worker();
    uint32_t t = serve(WK, wk, "svc", ZI_OK);
    uint32_t sent = 0, ended = 0;
    for (int step = 0; step < 20000; ++step) {
        uint32_t r = rnd(100);
        if (r < 30) {
            uint8_t from = rnd(2) ? FG : WK;
            uint32_t gen = from == FG ? fg : wk;
            int64_t h = request(from, gen, t, (uint8_t)step, 1 + rnd(ZI_MSG_MAX), 1 + rnd(20));
            if (h > 0) {
                sent++;
            } else {
                CHECK(h == ZI_BUSY || h == ZI_LIMIT || h == -100);
            }
        } else if (r < 55 && guests[WK].n_requests > 0) {
            uint32_t i = rnd(guests[WK].n_requests);
            reply(WK, wk, guests[WK].rid[i], 1, 1 + rnd(8));
        } else if (r < 85) {
            now_us += rnd(3000);
            core0_pass();
            dispatch_one(rnd(2) ? FG : WK);
        } else if (r < 87) {
            stop(FG, fg);
            fg = launch_fg();
        } else if (r < 88) {
            stop(WK, wk);
            wk = launch_worker();
            t = serve(WK, wk, "svc", ZI_OK);
        }
        CHECK(zi_count(FG) <= ZI_PER_CLIENT && zi_count(WK) <= ZI_PER_CLIENT);
        CHECK(zi_stats().queue_max <= ZI_QUEUE_DEPTH);
        for (uint8_t s = 0; s < 2; ++s) {
            guest_t *g = &guests[s];
            for (uint32_t i = 0; i < g->n_results; ++i) {
                CHECK(g->generation[i] == zeniba_sv_occupant(s));
                ended++;
            }
            g->n_results = 0;
            if (g->n_requests >= LOG - 1) {
                g->n_requests = 0;
            }
        }
        CHECK(locked == 0);
    }
    CHECK(ended <= sent && sent > 1000);
    zi_stats_t s = zi_stats();
    CHECK(s.results == ended);
    CHECK(s.results + s.abandoned + zi_count(0xff) >= s.requests);
    printf("host_ipc: random %u sent, %u ended, %u timeouts, %u peer gone, %u abandoned\n", sent, ended,
        s.timeouts, s.peer_gone, s.abandoned);
}

int main(void) {
    test_names();
    test_round_trip();
    test_limits();
    test_timeouts();
    test_deadlines_without_poll();
    test_peer_stop_and_name_reuse();
    test_client_stop();
    test_paused_client();
    test_discovery_grants_nothing();
    test_cancel_and_lost_handles();
    test_reply_to_cancelled_handle();
    test_random();
    printf("host_ipc: table %u bytes\n", (unsigned)zi_table_bytes());
    if (failures) {
        fprintf(stderr, "host_ipc: %d failures\n", failures);
        return 1;
    }
    printf("host_ipc: ok\n");
    return 0;
}
