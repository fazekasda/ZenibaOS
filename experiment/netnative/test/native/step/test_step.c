// SPDX-License-Identifier: Apache-2.0
//
// Host tests of firmware/net/net_step.c (N15) over the real N11 queue.
// run.sh builds this file under AddressSanitizer and
// UndefinedBehaviorSanitizer, under ThreadSanitizer, and plain, and builds
// planted mutants of net_step.c that must fail a named case.
//
// The fake port lock and the fake queue lock record whether they are held.
// Every engine and schedule hook fails the case if either is held. The fake
// schedule follows the N10 order: cancellations, then deadline checks, then
// turns rotating who goes first. It is a test stand-in for the Rust
// Schedule, which the binding row connects.
#define _GNU_SOURCE
#include <pthread.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "net_step.c"
#include "queue.c"

static const char *current;
static int failures;

static void fail(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    printf("FAIL %s: ", current);
    vprintf(fmt, ap);
    printf("\n");
    va_end(ap);
    failures++;
}

#define CHECK(cond)                                                                       \
    do {                                                                                  \
        if (!(cond)) {                                                                    \
            fail("line %d: %s", __LINE__, #cond);                                         \
            return;                                                                       \
        }                                                                                 \
    } while (0)

// Locks. The threaded case uses real mutexes; held flags are per lock.
static pthread_mutex_t qmutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t pmutex = PTHREAD_MUTEX_INITIALIZER;
static atomic_int qheld, pheld;
static atomic_int violations; // a hook under a lock, or nested locks
static atomic_int threaded;
static _Thread_local int my_qheld, my_pheld; // held by this thread

static void q_lock(void *ctx) {
    (void)ctx;
    if (my_pheld) {
        atomic_fetch_add(&violations, 1); // nesting
    }
    pthread_mutex_lock(&qmutex);
    atomic_store(&qheld, 1);
    my_qheld = 1;
}
static void q_unlock(void *ctx) {
    (void)ctx;
    my_qheld = 0;
    atomic_store(&qheld, 0);
    pthread_mutex_unlock(&qmutex);
}
static atomic_int live;
static void *q_alloc(void *ctx, size_t size) {
    (void)ctx;
    void *p = malloc(size);
    if (p != NULL) {
        atomic_fetch_add(&live, 1);
    }
    return p;
}
static void q_release(void *ctx, void *ptr, size_t size) {
    (void)ctx;
    (void)size;
    free(ptr);
    atomic_fetch_sub(&live, 1);
}
static const zn_queue_ops_t qops = {q_lock, q_unlock, q_alloc, q_release, NULL};

static void p_lock(void *ctx) {
    (void)ctx;
    if (my_qheld) {
        atomic_fetch_add(&violations, 1);
    }
    pthread_mutex_lock(&pmutex);
    atomic_store(&pheld, 1);
    my_pheld = 1;
}
static void p_unlock(void *ctx) {
    (void)ctx;
    my_pheld = 0;
    atomic_store(&pheld, 0);
    pthread_mutex_unlock(&pmutex);
}

// Fake clock: each hook advances it by tick; real_clock uses the host clock.
static uint32_t clock_us;
static uint32_t tick;
static int real_clock;
static uint32_t p_now(void *ctx) {
    (void)ctx;
    if (real_clock) {
        struct timespec ts;
        clock_gettime(CLOCK_MONOTONIC, &ts);
        return (uint32_t)((uint64_t)ts.tv_sec * 1000000u + (uint64_t)ts.tv_nsec / 1000u);
    }
    return clock_us;
}

// Every hook calls this: no lock held by this thread, advance the clock.
static void hook(void) {
    if (my_pheld || my_qheld) {
        atomic_fetch_add(&violations, 1);
    }
    clock_us += tick;
}

// Event log: letter and index.
static char log_kind[512];
static uint16_t log_index[512];
static int log_n;
static void record(char k, uint16_t i) {
    if (log_n < 512) {
        log_kind[log_n] = k;
        log_index[log_n] = i;
        log_n++;
    }
}
// Position of the first event of kind k (and index i if i >= 0), or -1.
static int first(char k, int i) {
    for (int n = 0; n < log_n; n++) {
        if (log_kind[n] == k && (i < 0 || log_index[n] == i)) {
            return n;
        }
    }
    return -1;
}
static int last(char k) {
    int at = -1;
    for (int n = 0; n < log_n; n++) {
        if (log_kind[n] == k) {
            at = n;
        }
    }
    return at;
}
static int count(char k, int i) {
    int c = 0;
    for (int n = 0; n < log_n; n++) {
        if (log_kind[n] == k && (i < 0 || log_index[n] == i)) {
            c++;
        }
    }
    return c;
}

// Fake N10 schedule over 32 indices.
static struct {
    uint32_t cancelled, deadlines, turns, handshake;
    int turning;
    uint32_t latest, last_first;
    int chosen, last_chosen;
    int begins;
} sch;

static int after(uint32_t set, uint32_t last_) {
    uint32_t above = last_ >= 31 ? 0 : set & (UINT32_MAX << last_ << 1);
    uint32_t from = above ? above : set;
    return from ? __builtin_ctz(from) : -1;
}
static void s_begin(void *ctx, const zn_step_ready_t *r) {
    (void)ctx;
    hook();
    sch.cancelled = r->cancelled;
    sch.deadlines = r->active & ~r->cancelled;
    sch.turns = sch.deadlines;
    sch.handshake = r->handshake;
    sch.turning = 0;
    sch.chosen = -1;
    sch.begins++;
    record('B', 0);
}
static int s_next(void *ctx, zn_step_work_t *w) {
    (void)ctx;
    hook();
    int i;
    if ((i = after(sch.cancelled, 31)) >= 0) {
        sch.cancelled &= ~(1u << i);
        *w = (zn_step_work_t){ZN_STEP_WORK_CANCEL, 0, (uint16_t)i};
        return 1;
    }
    if ((i = after(sch.deadlines, 31)) >= 0) {
        sch.deadlines &= ~(1u << i);
        *w = (zn_step_work_t){ZN_STEP_WORK_DEADLINE, 0, (uint16_t)i};
        return 1;
    }
    if (sch.turning) {
        i = after(sch.turns, sch.latest);
    } else {
        i = after(sch.turns, sch.last_first);
        if (i >= 0) {
            sch.turning = 1;
            sch.last_first = (uint32_t)i;
            sch.chosen = after(sch.turns & sch.handshake, (uint32_t)sch.last_chosen);
        }
    }
    if (i < 0) {
        return 0;
    }
    sch.turns &= ~(1u << i);
    sch.latest = (uint32_t)i;
    int hs = sch.chosen == i;
    if (hs) {
        sch.last_chosen = i;
        sch.chosen = -1;
    }
    *w = (zn_step_work_t){ZN_STEP_WORK_TURN, (uint8_t)hs, (uint16_t)i};
    return 1;
}
static void s_end(void *ctx, uint16_t i) {
    (void)ctx;
    hook();
    uint32_t keep = ~(1u << i);
    sch.cancelled &= keep;
    sch.deadlines &= keep;
    sch.turns &= keep;
    if (sch.chosen == i) {
        sch.last_chosen = i;
        sch.chosen = -1;
    }
    record('E', i);
}

// Fake engine.
static zn_step_t st;
static zn_queue_t q;
static zn_step_ready_t ready;
static uint32_t expire; // indices whose deadline ends them
static uint32_t gen_seen[ZN_STEP_INDICES], flags_seen[ZN_STEP_INDICES];
static atomic_uint delivered; // sum of completion counts
static int stopped_calls;
static void (*on_turn)(uint16_t index);
static atomic_int commands_seen;

static void e_ready(void *ctx, zn_step_ready_t *r) {
    (void)ctx;
    hook();
    *r = ready;
}
static void e_close(void *ctx, const zn_identity_t *id) {
    (void)ctx;
    hook();
    ready.active &= ~(1u << id->index);
    record('X', id->index);
}
static void e_completion(void *ctx, uint16_t i, uint32_t g, uint32_t f, uint32_t c) {
    (void)ctx;
    hook();
    gen_seen[i] = g;
    flags_seen[i] = f;
    atomic_fetch_add(&delivered, c);
    record('P', i);
}
static void e_command(void *ctx, const zn_queue_item_t *it) {
    (void)ctx;
    hook();
    atomic_fetch_add(&commands_seen, 1);
    record('C', it->command.identity.index);
}
static void e_stopped(void *ctx) {
    (void)ctx;
    hook();
    stopped_calls++;
    record('S', 0);
}
static void e_cancel(void *ctx, uint16_t i) {
    (void)ctx;
    hook();
    ready.cancelled &= ~(1u << i);
    record('K', i);
}
static int e_deadline(void *ctx, uint16_t i, uint32_t now) {
    (void)ctx;
    (void)now;
    hook();
    record('D', i);
    if (expire & (1u << i)) {
        ready.active &= ~(1u << i);
        return 1;
    }
    return 0;
}
static void e_turn(void *ctx, uint16_t i, int hs) {
    (void)ctx;
    hook();
    record(hs ? 'H' : 'T', i);
    if (on_turn) {
        on_turn(i);
    }
}

static const zn_step_ops_t sops = {
    {s_begin, s_next, s_end},
    {e_ready, e_close, e_completion, e_command, e_stopped, e_cancel, e_deadline, e_turn},
    {p_lock, p_unlock, p_now},
    NULL,
    NULL,
    NULL,
};

static void setup(const char *name) {
    current = name;
    atomic_store(&violations, 0);
    atomic_store(&live, 0);
    atomic_store(&threaded, 0);
    atomic_store(&delivered, 0);
    atomic_store(&commands_seen, 0);
    memset(&sch, 0, sizeof(sch));
    sch.last_first = 31;
    sch.latest = 31;
    sch.last_chosen = 31;
    memset(&ready, 0, sizeof(ready));
    memset(gen_seen, 0, sizeof(gen_seen));
    memset(flags_seen, 0, sizeof(flags_seen));
    expire = 0;
    stopped_calls = 0;
    on_turn = NULL;
    clock_us = 0;
    tick = 0;
    real_clock = 0;
    log_n = 0;
    if (zn_queue_init(&q, &qops) != ZN_STATUS_OK || zn_step_init(&st, &sops, &q) != ZN_STATUS_OK) {
        fail("init");
    }
}

static zn_identity_t ident(uint16_t index, uint32_t seq) {
    zn_identity_t id = {7, 3, 2, seq, index, 1, 0};
    return id;
}
static int open_id(uint16_t index) {
    zn_identity_t id = ident(index, 1);
    return zn_queue_open(&q, &id) == ZN_STATUS_OK;
}
static int close_id(uint16_t index) {
    zn_identity_t id = ident(index, 1);
    return zn_queue_close(&q, &id) == ZN_STATUS_OK;
}
static int submit(uint16_t index, uint32_t len) {
    static uint8_t bytes[ZN_QUEUE_MAX_BYTES];
    zn_command_t c;
    memset(&c, 0, sizeof(c));
    c.identity = ident(index, 1);
    c.operation = 1;
    c.length = len;
    c.kind = 1;
    return zn_queue_submit(&q, &c, bytes) == ZN_STATUS_OK;
}
static void signal_port(uint16_t index, uint32_t gen, uint32_t flags) {
    p_lock(NULL);
    zn_step_port_signal(&st, index, gen, flags);
    p_unlock(NULL);
}

static int clean(void) {
    if (atomic_load(&violations) != 0) {
        fail("%d hook calls or nested locks under a lock", atomic_load(&violations));
        return 0;
    }
    zn_queue_item_t it;
    while (zn_queue_take(&q, &it) == ZN_STATUS_OK) {
        zn_queue_done(&q, &it);
    }
    if (atomic_load(&live) != 0) {
        fail("%d allocations leaked", atomic_load(&live));
        return 0;
    }
    return 1;
}

static void case_init(void) {
    setup("init refuses a missing hook or queue");
    zn_step_ops_t bad = sops;
    bad.engine.turn = NULL;
    zn_step_t s2;
    CHECK(zn_step_init(&s2, &bad, &q) == ZN_STATUS_INVALID);
    bad = sops;
    bad.schedule.end = NULL;
    CHECK(zn_step_init(&s2, &bad, &q) == ZN_STATUS_INVALID);
    CHECK(zn_step_init(&s2, &sops, NULL) == ZN_STATUS_INVALID);
    CHECK(zn_step_port_signal(&st, ZN_STEP_INDICES, 1, 1) == ZN_STATUS_INVALID);
    CHECK(zn_step_port_signal(&st, 0, 1, 0) == ZN_STATUS_INVALID);
    CHECK(clean());
}

static void case_order(void) {
    setup("closes are released before completions, commands and work");
    for (uint16_t i = 1; i <= 4; i++) {
        CHECK(open_id(i));
    }
    CHECK(submit(1, 8));
    CHECK(submit(2, 0));
    CHECK(close_id(3));
    CHECK(close_id(4));
    signal_port(2, 9, 1);
    ready.active = (1u << 1) | (1u << 2) | (1u << 5);
    ready.cancelled = (1u << 6) | (1u << 0);
    CHECK(zn_step_run(&st, 1000000) == ZN_STATUS_OK);
    // X3 X4 P2 C1 C2 B K0 K6 D1 D2 D5 T..
    CHECK(first('X', 3) == 0 && first('X', 4) == 1);
    CHECK(first('P', 2) == 2);
    CHECK(first('C', 1) == 3 && first('C', 2) == 4);
    CHECK(first('B', -1) == 5);
    CHECK(first('K', 0) == 6 && first('K', 6) == 7);
    CHECK(last('K') < first('D', -1));
    CHECK(count('D', -1) == 3 && count('T', -1) + count('H', -1) == 3);
    CHECK(last('D') < first('T', -1));
    CHECK(clean());
}

static void case_close_open_pass(void) {
    setup("a close during an open pass ends the index");
    for (uint16_t i = 0; i < 4; i++) {
        CHECK(open_id(i));
    }
    ready.active = 0xF;
    tick = 10;
    // Budget allows the begin, the four deadline checks and one turn.
    CHECK(zn_step_run(&st, 115) == ZN_STATUS_OK);
    CHECK(st.pass_open);
    int turns = count('T', -1);
    CHECK(turns >= 1 && turns < 4);
    CHECK(close_id(3));
    CHECK(zn_step_run(&st, 1000000) == ZN_STATUS_OK);
    CHECK(first('X', 3) >= 0 && first('E', 3) > first('X', 3));
    CHECK(count('T', 3) == 0);
    CHECK(sch.begins == 1);
    CHECK(clean());
}

static void case_resume(void) {
    setup("a pass out of time resumes with next, not begin");
    ready.active = 0xFF;
    tick = 10;
    zn_step_stats_t stats;
    int steps = 0;
    while (count('T', -1) + count('H', -1) < 8 && steps < 64) {
        CHECK(zn_step_run(&st, 25) == ZN_STATUS_OK);
        steps++;
        zn_step_stats(&st, &stats);
        CHECK(stats.last_us <= 25 + 3 * tick);
    }
    CHECK(sch.begins == 1);
    CHECK(steps > 2);
    for (int i = 0; i < 8; i++) {
        CHECK(count('T', i) + count('H', i) == 1);
        CHECK(count('D', i) == 1);
    }
    zn_step_stats(&st, &stats);
    CHECK(stats.resumes == (uint32_t)steps - 1);
    CHECK(stats.max_work <= ZN_STEP_MAX_WORK);
    // The next pass rotates who goes first.
    int first_turn = log_index[first('T', -1)];
    log_n = 0;
    while (st.pass_open || log_n == 0) {
        CHECK(zn_step_run(&st, 1000000) == ZN_STATUS_OK);
    }
    CHECK(zn_step_run(&st, 1000000) == ZN_STATUS_OK);
    CHECK(sch.begins >= 2);
    CHECK(log_index[first('T', -1)] != first_turn);
    CHECK(clean());
}

static void case_deadline(void) {
    setup("an ended deadline gets no turn");
    ready.active = 0x7;
    expire = 0x2;
    CHECK(zn_step_run(&st, 1000000) == ZN_STATUS_OK);
    CHECK(first('E', 1) > first('D', 1));
    CHECK(count('T', 1) == 0 && count('H', 1) == 0);
    CHECK(count('T', 0) + count('H', 0) == 1 && count('T', 2) + count('H', 2) == 1);
    CHECK(clean());
}

static int reentered;
static int in_turn;
static void turn_reenters_port(uint16_t i) {
    if (in_turn) { // the step ran again inside a hook
        reentered = -1;
        return;
    }
    in_turn = 1;
    // The port completes synchronously while the hook holds the port lock.
    p_lock(NULL);
    if (zn_step_port_signal(&st, i, 5, 1u << i) != ZN_STATUS_OK) {
        reentered = -1;
    }
    p_unlock(NULL);
    // A hook that calls the step again is refused.
    if (zn_step_run(&st, 1000) != ZN_STATUS_BUSY) {
        reentered = -1;
    }
    // And may submit to the queue.
    if (!submit(i, 4)) {
        reentered = -1;
    }
    if (reentered >= 0) {
        reentered++;
    }
    in_turn = 0;
}

static void case_reentrant(void) {
    setup("reentrant port completions wait for the next step");
    reentered = 0;
    in_turn = 0;
    for (uint16_t i = 0; i < 3; i++) {
        CHECK(open_id(i));
    }
    ready.active = 0x7;
    on_turn = turn_reenters_port;
    CHECK(zn_step_run(&st, 1000000) == ZN_STATUS_OK);
    CHECK(reentered == 3);
    CHECK(count('P', -1) == 0 && count('C', -1) == 0);
    on_turn = NULL;
    CHECK(zn_step_run(&st, 1000000) == ZN_STATUS_OK);
    CHECK(count('P', -1) == 3 && count('C', -1) == 3);
    for (int i = 0; i < 3; i++) {
        CHECK(flags_seen[i] == 1u << i && gen_seen[i] == 5);
    }
    zn_step_stats_t stats;
    zn_step_stats(&st, &stats);
    CHECK(stats.refused == 3 && stats.steps == 2);
    CHECK(stats.pending_peak == 3 && stats.queue_peak == 3);
    CHECK(atomic_load(&delivered) == 3);
    CHECK(clean());
}

static void case_generation(void) {
    setup("a new generation replaces the slot");
    signal_port(4, 1, 0x1);
    signal_port(4, 1, 0x2);
    signal_port(4, 2, 0x4);
    signal_port(4, 2, 0x8);
    CHECK(zn_step_run(&st, 1000000) == ZN_STATUS_OK);
    CHECK(count('P', 4) == 1);
    CHECK(gen_seen[4] == 2 && flags_seen[4] == 0xC);
    CHECK(atomic_load(&delivered) == 2);
    CHECK(zn_step_run(&st, 1000000) == ZN_STATUS_OK);
    CHECK(count('P', 4) == 1);
    CHECK(clean());
}

static void case_stop(void) {
    setup("stop releases every open identity and reports STOPPED once");
    for (uint16_t i = 0; i < 3; i++) {
        CHECK(open_id(i));
        CHECK(submit(i, 16));
    }
    ready.active = 0x7;
    zn_queue_stop(&q);
    CHECK(zn_step_run(&st, 1000000) == ZN_STATUS_OK);
    CHECK(count('X', -1) == 3 && count('C', -1) == 0);
    CHECK(stopped_calls == 1 && last('X') < first('S', -1));
    CHECK(count('B', -1) == 0 && count('T', -1) == 0);
    CHECK(zn_step_run(&st, 1000000) == ZN_STATUS_OK);
    CHECK(stopped_calls == 1);
    CHECK(clean());
}

static void case_bounds(void) {
    setup("one step takes a bounded number of items and work");
    for (uint16_t i = 0; i < ZN_STEP_INDICES; i++) {
        CHECK(open_id(i));
    }
    for (uint16_t i = 0; i < ZN_QUEUE_DEPTH; i++) {
        CHECK(submit(i, ZN_QUEUE_MAX_BYTES));
    }
    for (uint16_t i = 0; i < ZN_STEP_INDICES; i++) {
        signal_port(i, 1, 1);
    }
    for (uint16_t i = ZN_QUEUE_DEPTH; i < ZN_STEP_INDICES; i++) {
        CHECK(close_id(i));
    }
    ready.active = (1u << ZN_QUEUE_DEPTH) - 1u;
    ready.handshake = ready.active;
    CHECK(zn_step_run(&st, UINT32_MAX) == ZN_STATUS_OK);
    zn_step_stats_t stats;
    zn_step_stats(&st, &stats);
    CHECK(stats.queue_peak == ZN_QUEUE_DEPTH);
    CHECK(stats.items_peak == ZN_STEP_INDICES);
    CHECK(stats.items_peak <= ZN_STEP_MAX_ITEMS);
    CHECK(stats.pending_peak == ZN_STEP_INDICES);
    CHECK(stats.max_work <= ZN_STEP_MAX_WORK);
    CHECK(count('H', -1) == 1);
    CHECK(clean());
}

// Two other threads: a port that signals completions and a producer that
// submits commands, while core 0 runs steps. Nothing is lost or repeated.
#define ROUNDS 20000
static atomic_int go;
static void *port_thread(void *arg) {
    (void)arg;
    while (!atomic_load(&go)) {
    }
    for (int n = 0; n < ROUNDS; n++) {
        p_lock(NULL);
        zn_step_port_signal(&st, (uint16_t)(n % ZN_STEP_INDICES), 1, 1u << (n % 7));
        p_unlock(NULL);
    }
    return NULL;
}
static atomic_int submitted;
static void *producer_thread(void *arg) {
    (void)arg;
    while (!atomic_load(&go)) {
    }
    for (int n = 0; n < ROUNDS / 10; n++) {
        if (submit((uint16_t)(n % 4), (uint32_t)(n % 64))) {
            atomic_fetch_add(&submitted, 1);
        }
    }
    return NULL;
}

static void case_threads(void) {
    setup("completions and commands from other cores are delivered once");
    atomic_store(&threaded, 1);
    atomic_store(&submitted, 0);
    atomic_store(&go, 0);
    for (uint16_t i = 0; i < 4; i++) {
        CHECK(open_id(i));
    }
    ready.active = 0xF;
    pthread_t a, b;
    pthread_create(&a, NULL, port_thread, NULL);
    pthread_create(&b, NULL, producer_thread, NULL);
    atomic_store(&go, 1);
    void *ra = NULL;
    int joined = 0;
    for (int n = 0; n < 1000000 && !joined; n++) {
        log_n = 0;
        zn_step_run(&st, 1000000);
        if (pthread_tryjoin_np(a, &ra) == 0) {
            joined = 1;
        }
    }
    CHECK(joined);
    pthread_join(b, NULL);
    for (int n = 0; n < 3; n++) {
        zn_step_run(&st, 1000000);
    }
    CHECK(atomic_load(&delivered) == ROUNDS);
    CHECK(atomic_load(&commands_seen) == atomic_load(&submitted));
    zn_step_stats_t stats;
    zn_step_stats(&st, &stats);
    CHECK(stats.signals == ROUNDS);
    CHECK(stats.items_peak <= ZN_STEP_MAX_ITEMS && stats.pending_peak <= ZN_STEP_INDICES);
    CHECK(clean());
}

static uint32_t overrun_at; // the turn of this index stalls the clock
static void turn_overruns(uint16_t i) {
    if (i == overrun_at) {
        clock_us += 13081;
    }
}

static void case_overrun(void) {
    setup("a pass that fits begins anew each step; an overrun resumes");
    ready.active = UINT32_MAX;
    tick = 1;
    zn_step_stats_t s;
    for (int n = 0; n < 10; n++) {
        CHECK(zn_step_run(&st, 5000) == ZN_STATUS_OK);
    }
    zn_step_stats(&st, &s);
    CHECK(s.passes == 10 && s.steps == 10 && sch.begins == 10);
    CHECK(s.max_work == ZN_STEP_MAX_WORK);
    // One turn stalls the clock past the budget: the step stops after it and
    // the next step finishes the same pass without a begin.
    log_n = 0;
    overrun_at = 5;
    on_turn = turn_overruns;
    CHECK(zn_step_run(&st, 5000) == ZN_STATUS_OK);
    zn_step_stats(&st, &s);
    CHECK(st.pass_open && s.max_us >= 13081 && s.passes == 11);
    uint32_t resumes = s.resumes;
    CHECK(count('T', 5) + count('H', 5) == 1);
    int before = count('T', -1) + count('H', -1);
    CHECK(before < 32);
    on_turn = NULL;
    CHECK(zn_step_run(&st, 5000) == ZN_STATUS_OK);
    zn_step_stats(&st, &s);
    // The resumed step finishes the same pass and begins no new one.
    CHECK(!st.pass_open && sch.begins == 11 && s.passes == 11 && s.resumes == resumes + 1);
    CHECK(count('B', -1) == 1); // pass 11, begun in the overrun step
    for (int i = 0; i < 32; i++) {
        CHECK(count('T', i) + count('H', i) == 1);
    }
    // The step after it begins the next pass.
    CHECK(zn_step_run(&st, 5000) == ZN_STATUS_OK);
    CHECK(sch.begins == 12 && count('B', -1) == 2);
    CHECK(clean());
}

// A measurement on the host clock, printed for the PR. Not a device figure.
static void case_measure(void) {
    setup("measure per-step time and peaks on the host clock");
    real_clock = 1;
    for (uint16_t i = 0; i < ZN_STEP_INDICES; i++) {
        CHECK(open_id(i));
    }
    ready.active = UINT32_MAX;
    ready.handshake = 0x1;
    for (int round = 0; round < 1000; round++) {
        for (uint16_t i = 0; i < ZN_QUEUE_DEPTH; i++) {
            submit((uint16_t)((round + i) % ZN_STEP_INDICES), ZN_QUEUE_MAX_BYTES);
        }
        for (uint16_t i = 0; i < ZN_STEP_INDICES; i++) {
            signal_port(i, 1, 1);
        }
        log_n = 0;
        CHECK(zn_step_run(&st, 5000) == ZN_STATUS_OK);
    }
    zn_step_stats_t s;
    zn_step_stats(&st, &s);
    printf("note measure: steps %u max_us %u last_us %u passes %u resumes %u max_work %u "
           "queue_peak %u items_peak %u pending_peak %u commands %u\n",
           s.steps, s.max_us, s.last_us, s.passes, s.resumes, s.max_work, s.queue_peak,
           s.items_peak, s.pending_peak, s.commands);
    // The host clock can stall a step (preemption, sanitizers), so a pass may
    // resume. Only invariants that hold for any timing are checked here.
    CHECK(s.passes >= 1 && s.passes <= s.steps && s.resumes < s.steps);
    CHECK(s.work >= s.steps && s.commands == 1000u * ZN_QUEUE_DEPTH);
    CHECK(s.queue_peak == ZN_QUEUE_DEPTH && s.pending_peak == ZN_STEP_INDICES);
    CHECK(s.max_work <= ZN_STEP_MAX_WORK);
    CHECK(clean());
}

#define RUN(c)                                                                            \
    do {                                                                                  \
        int before = failures;                                                            \
        c();                                                                              \
        if (failures == before) {                                                         \
            printf("ok   %s\n", current);                                                 \
        }                                                                                 \
    } while (0)

int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);
    RUN(case_init);
    RUN(case_order);
    RUN(case_close_open_pass);
    RUN(case_resume);
    RUN(case_deadline);
    RUN(case_reentrant);
    RUN(case_generation);
    RUN(case_stop);
    RUN(case_bounds);
    RUN(case_threads);
    RUN(case_overrun);
    RUN(case_measure);
    if (failures) {
        printf("%d failures\n", failures);
        return 1;
    }
    printf("step tests: all passed\n");
    return 0;
}
