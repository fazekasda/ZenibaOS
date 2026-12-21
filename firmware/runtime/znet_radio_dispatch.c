// SPDX-License-Identifier: Apache-2.0
//
// Core 0 dispatch of the radio service (plan row N88, admission and ordering N90).
// See znet_radio_dispatch.h for the protocol, the ordering argument and the bounds.

#include <stdatomic.h>
#include <string.h>

#include "znet_radio.h"
#include "znet_radio_board.h"
#include "znet_radio_dispatch.h"
#include "znet_radio_service.h"

enum {
    OP_CLAIM = 1,
    OP_RELEASE,
    OP_SWITCH,
    OP_CONFIGURE,
    OP_CLIENTS,
    OP_CAPABILITIES,
    OP_HOLDER,
    OP_OWNER_STOPPED,
    OP_FORCE_STOP,
    OP_RESET,
};

enum {
    ST_IDLE = 0,
    ST_POSTED,   // core 1 published a call and waits
    ST_TAKEN,    // core 0 is running it
    ST_DONE,     // core 0 wrote the answer; core 1 reads it
    ST_ABANDONED, // core 1 gave up while core 0 ran the call; core 0 discards it
};

// One call and its answer. Arguments are written by core 1 before POSTED;
// results by core 0 before DONE.
typedef struct {
    uint8_t op;
    uint8_t slot;
    uint8_t takeover;
    uint8_t cause;
    uint32_t seq;
    uint32_t generation;
    uint32_t cap;
    int32_t rc;
    int32_t fresh;
    znr_grant_t grant;
    znr_target_t target; // the switch target: wiped by the core that used it
    znr_config_t config;
    znr_grant_t out_grant;
    znr_caps_t caps;
    uint8_t macs[ZNR_CLIENTS_MAX][6];
} zrd_call_t;

static struct {
    _Atomic bool admit;         // admission: true while open (core 0 writes)
    _Atomic uint32_t state;     // the mailbox state
    _Atomic uint32_t inflight;  // core 1 callers inside post, entry to exit
    uint32_t next_seq;          // core 1, while it owns the mailbox
    uint32_t reply_seq;         // core 0: the sequence number of the answer in call
    zrd_call_t call;
    znr_dispatch_stats_t stats;
} M = {.admit = true}; // open from the start, as before admission existed

static void wipe(void *p, size_t n) {
    volatile uint8_t *q = (volatile uint8_t *)p;
    while (n--) {
        *q++ = 0;
    }
}

static bool on_hw_core(void) {
    return zrb_core() == ZRB_HW_CORE;
}

static bool time_reached(uint32_t now, uint32_t deadline) {
    return (int32_t)(now - deadline) >= 0;
}

// Compare-and-swap of the mailbox state, sequentially consistent: the admission
// and state handshake of the header depends on one total order.
static bool state_cas(uint32_t expected, uint32_t desired) {
    return atomic_compare_exchange_strong_explicit(&M.state, &expected, desired,
        memory_order_seq_cst, memory_order_seq_cst);
}

// ---- core 1: post and wait --------------------------------------------------

// Posts the call and waits for core 0's answer. ZNR_OK when the answer belongs
// to this call and c holds it; ZNR_E_BUSY otherwise, with c's results unset.
// The adapter table, or NULL before the runtime is initialised. Every table use
// goes through here, so a call before init is refused (INVAL) and reaches no
// adapter entry, and so no serial lock.
static const znr_service_t *live_table(void) {
    return zrb_ready() ? znr_radio_service_table() : NULL;
}

static int post_admitted(zrd_call_t *c);

// Entry and exit of a post. The in-flight counter covers the whole post, including
// a retraction and an abandonment, so reopen and the idle wait see every caller.
static int post(zrd_call_t *c) {
    atomic_fetch_add_explicit(&M.inflight, 1, memory_order_seq_cst);
    int status = post_admitted(c);
    atomic_fetch_sub_explicit(&M.inflight, 1, memory_order_seq_cst);
    return status;
}

static int post_admitted(zrd_call_t *c) {
    // Fast refusal. The authoritative check is the re-read after the publish below.
    if (!atomic_load_explicit(&M.admit, memory_order_seq_cst) ||
        atomic_load_explicit(&M.state, memory_order_seq_cst) != ST_IDLE) {
        M.stats.busy++;
        return ZNR_E_BUSY;
    }
    ZRD_HOOK("admitted");
    if (++M.next_seq == 0) {
        ++M.next_seq;
    }
    c->seq = M.next_seq;
    M.call = *c; // core 0 does not read the call while the state is IDLE
    if (!state_cas(ST_IDLE, ST_POSTED)) {
        M.stats.busy++; // the state moved between the check and the swap
        wipe(&M.call.target, sizeof M.call.target);
        return ZNR_E_BUSY;
    }
    M.stats.posted++;
    ZRD_HOOK("published");

    // Re-check admission after the publish. A close that stored "closed" before
    // this load either is seen here (retract), or it reads POSTED after its store
    // and drops the call itself. Either way no call is taken after the close.
    if (!atomic_load_explicit(&M.admit, memory_order_seq_cst)) {
        // Retract. A call core 0 dropped in the meantime is wiped by core 0, so core 1
        // wipes only a call it moved out of POSTED itself. Only that core may wipe.
        if (state_cas(ST_POSTED, ST_IDLE)) {
            wipe(&M.call.target, sizeof M.call.target);
        }
        M.stats.busy++;
        return ZNR_E_BUSY;
    }

    // Who wipes the switch target. Core 1 wipes only a call it moved out of POSTED
    // itself (a timeout) or one it has read as answered; core 0 wipes a call it ran or
    // dropped. A call dropped by close reaches IDLE before core 0 wipes it, so core 1
    // does not wipe on IDLE. The next publish cannot race that wipe: close runs with
    // admission closed, and reopen, which must precede any publish, runs after it.
    bool owned = false;
    uint32_t deadline = zrb_now_ms() + ZRD_WAIT_MS;
    uint32_t taken_deadline = 0;
    bool taken_seen = false;
    bool answered = false;
    for (;;) {
        ZRD_HOOK("wait");
        uint32_t st = atomic_load_explicit(&M.state, memory_order_acquire);
        if (st == ST_DONE) {
            answered = true;
            break;
        }
        if (st == ST_IDLE) {
            break; // dropped by core 0 (close or drop) before it ran
        }
        if (st == ST_POSTED && time_reached(zrb_now_ms(), deadline)) {
            if (state_cas(ST_POSTED, ST_IDLE)) {
                owned = true;
                M.stats.timeouts++; // core 0 will not take it now
                if (c->op == OP_OWNER_STOPPED || c->op == OP_FORCE_STOP || c->op == OP_RESET) {
                    M.stats.void_timeouts++; // the lifecycle call did not happen
                }
                break;
            }
            continue; // core 0 took it just now: wait for the answer
        }
        if (st == ST_TAKEN) {
            uint32_t now = zrb_now_ms();
            if (!taken_seen) {
                taken_seen = true;
                taken_deadline = now + ZRD_TAKEN_WAIT_MS;
            } else if (time_reached(now, taken_deadline)) {
                if (state_cas(ST_TAKEN, ST_ABANDONED)) {
                    // Core 0 runs the call to its end and frees the mailbox. Core 1
                    // must not touch the call from here on.
                    M.stats.abandoned++;
                    return ZNR_E_BUSY;
                }
                continue; // core 0 finished just now: the answer is ready
            }
        }
        ZRD_RELAX();
    }

    int status = ZNR_E_BUSY;
    if (answered) {
        // Core 0 wiped the target before it published DONE, so the read is ordered.
        if (M.reply_seq == c->seq) {
            *c = M.call;
            status = ZNR_OK;
        } else {
            M.stats.stale++;
        }
        (void)state_cas(ST_DONE, ST_IDLE);
        wipe(&M.call.target, sizeof M.call.target);
    } else if (owned) {
        wipe(&M.call.target, sizeof M.call.target);
    }
    return status;
}

// ---- core 1: the table ------------------------------------------------------

static int svc_claim(void *ctx, uint8_t slot, uint32_t generation, int takeover, znr_grant_t *out,
    int *fresh) {
    if (on_hw_core()) {
        M.stats.direct++;
        const znr_service_t *s = live_table();
        return s != NULL ? s->claim(ctx, slot, generation, takeover, out, fresh) : ZNR_E_INVAL;
    }
    zrd_call_t c;
    memset(&c, 0, sizeof c);
    c.op = OP_CLAIM;
    c.slot = slot;
    c.generation = generation;
    c.takeover = takeover ? 1 : 0;
    if (post(&c) != ZNR_OK) {
        return ZNR_E_BUSY;
    }
    if (c.rc == ZNR_OK) {
        *out = c.out_grant;
        *fresh = c.fresh != 0 ? 1 : 0;
    }
    return c.rc;
}

static int svc_release(void *ctx, const znr_grant_t *grant) {
    if (on_hw_core()) {
        M.stats.direct++;
        const znr_service_t *s = live_table();
        return s != NULL ? s->release(ctx, grant) : ZNR_E_INVAL;
    }
    zrd_call_t c;
    memset(&c, 0, sizeof c);
    c.op = OP_RELEASE;
    c.grant = *grant;
    if (post(&c) != ZNR_OK) {
        return ZNR_E_BUSY;
    }
    return c.rc;
}

static int svc_switch(void *ctx, const znr_grant_t *grant, const znr_target_t *target) {
    if (on_hw_core()) {
        M.stats.direct++;
        const znr_service_t *s = live_table();
        return s != NULL ? s->switch_to(ctx, grant, target) : ZNR_E_INVAL;
    }
    zrd_call_t c;
    memset(&c, 0, sizeof c);
    c.op = OP_SWITCH;
    c.grant = *grant;
    c.target = *target;
    int status = post(&c);
    wipe(&c.target, sizeof c.target);
    return status != ZNR_OK ? ZNR_E_BUSY : c.rc;
}

static int svc_configure(void *ctx, const znr_grant_t *grant, const znr_config_t *config) {
    if (on_hw_core()) {
        M.stats.direct++;
        const znr_service_t *s = live_table();
        return s != NULL ? s->configure(ctx, grant, config) : ZNR_E_INVAL;
    }
    zrd_call_t c;
    memset(&c, 0, sizeof c);
    c.op = OP_CONFIGURE;
    c.grant = *grant;
    c.config = *config;
    if (post(&c) != ZNR_OK) {
        return ZNR_E_BUSY;
    }
    return c.rc;
}

static int svc_clients(void *ctx, const znr_grant_t *grant, uint8_t macs[][6], uint32_t cap) {
    if (on_hw_core()) {
        M.stats.direct++;
        const znr_service_t *s = live_table();
        return s != NULL ? s->clients(ctx, grant, macs, cap) : ZNR_E_INVAL;
    }
    if (cap > ZNR_CLIENTS_MAX) {
        cap = ZNR_CLIENTS_MAX;
    }
    zrd_call_t c;
    memset(&c, 0, sizeof c);
    c.op = OP_CLIENTS;
    c.grant = *grant;
    c.cap = cap;
    if (post(&c) != ZNR_OK) {
        return ZNR_E_BUSY;
    }
    if (c.rc > 0) {
        uint32_t n = (uint32_t)c.rc < cap ? (uint32_t)c.rc : cap;
        memcpy(macs, c.macs, (size_t)n * 6u);
        return (int)n;
    }
    return c.rc;
}

static void svc_capabilities(void *ctx, znr_caps_t *out) {
    if (on_hw_core()) {
        M.stats.direct++;
        const znr_service_t *s = live_table();
        if (s != NULL) {
            s->capabilities(ctx, out);
        } else {
            memset(out, 0, sizeof *out);
        }
        return;
    }
    zrd_call_t c;
    memset(&c, 0, sizeof c);
    c.op = OP_CAPABILITIES;
    if (post(&c) != ZNR_OK) {
        memset(out, 0, sizeof *out);
        return;
    }
    *out = c.caps;
}

static int svc_holder(void *ctx, znr_grant_t *out) {
    if (on_hw_core()) {
        M.stats.direct++;
        const znr_service_t *s = live_table();
        return s != NULL ? s->holder(ctx, out) : 0;
    }
    zrd_call_t c;
    memset(&c, 0, sizeof c);
    c.op = OP_HOLDER;
    if (post(&c) != ZNR_OK || c.rc != 1) {
        return 0;
    }
    *out = c.out_grant;
    return 1;
}

static void svc_owner_stopped(void *ctx, uint8_t slot, uint32_t generation) {
    if (on_hw_core()) {
        M.stats.direct++;
        const znr_service_t *s = live_table();
        if (s != NULL) {
            s->owner_stopped(ctx, slot, generation);
        }
        return;
    }
    zrd_call_t c;
    memset(&c, 0, sizeof c);
    c.op = OP_OWNER_STOPPED;
    c.slot = slot;
    c.generation = generation;
    (void)post(&c);
}

static void svc_force_stop(void *ctx, uint8_t cause) {
    if (on_hw_core()) {
        M.stats.direct++;
        const znr_service_t *s = live_table();
        if (s != NULL) {
            s->force_stop(ctx, cause);
        }
        return;
    }
    zrd_call_t c;
    memset(&c, 0, sizeof c);
    c.op = OP_FORCE_STOP;
    c.cause = cause;
    (void)post(&c);
}

static void svc_reset(void *ctx) {
    if (on_hw_core()) {
        M.stats.direct++;
        const znr_service_t *s = live_table();
        if (s != NULL) {
            s->reset(ctx);
        }
        return;
    }
    zrd_call_t c;
    memset(&c, 0, sizeof c);
    c.op = OP_RESET;
    (void)post(&c);
}

static const znr_service_t dispatch_table = {
    .claim = svc_claim,
    .release = svc_release,
    .switch_to = svc_switch,
    .configure = svc_configure,
    .clients = svc_clients,
    .capabilities = svc_capabilities,
    .holder = svc_holder,
    .owner_stopped = svc_owner_stopped,
    .force_stop = svc_force_stop,
    .reset = svc_reset,
};

const znr_service_t *znr_radio_dispatch_table(void) {
    return &dispatch_table;
}

// ---- core 0 -----------------------------------------------------------------

// Carries out one call on the adapter's table. A table that is not bound
// yet refuses with ZNR_E_INVAL, and the core 1 caller sees that refusal.
static void serve(zrd_call_t *c) {
    const znr_service_t *s = live_table();
    if (s == NULL) {
        c->rc = ZNR_E_INVAL;
        return;
    }
    switch (c->op) {
    case OP_CLAIM: {
        int fresh = 0;
        c->rc = s->claim(NULL, c->slot, c->generation, c->takeover, &c->out_grant, &fresh);
        c->fresh = fresh;
        break;
    }
    case OP_RELEASE:
        c->rc = s->release(NULL, &c->grant);
        break;
    case OP_SWITCH:
        c->rc = s->switch_to(NULL, &c->grant, &c->target);
        break;
    case OP_CONFIGURE:
        c->rc = s->configure(NULL, &c->grant, &c->config);
        break;
    case OP_CLIENTS:
        c->rc = s->clients(NULL, &c->grant, c->macs, c->cap);
        break;
    case OP_CAPABILITIES:
        s->capabilities(NULL, &c->caps);
        c->rc = ZNR_OK;
        break;
    case OP_HOLDER:
        c->rc = s->holder(NULL, &c->out_grant);
        break;
    case OP_OWNER_STOPPED:
        s->owner_stopped(NULL, c->slot, c->generation);
        c->rc = ZNR_OK;
        break;
    case OP_FORCE_STOP:
        s->force_stop(NULL, c->cause);
        c->rc = ZNR_OK;
        break;
    case OP_RESET:
        s->reset(NULL);
        c->rc = ZNR_OK;
        break;
    default:
        c->rc = ZNR_E_INVAL;
        break;
    }
}

void znr_radio_dispatch_poll(void) {
    // Only core 0 runs posted calls. Off core 0 the poll changes nothing: the
    // adapter must never run on core 1, and a posted call stays for core 0.
    if (!on_hw_core()) {
        M.stats.wrong_core++;
        return;
    }
    // While admission is closed nothing is taken, so no call published after a
    // close reaches the adapter. A POSTED call left by a racing publish is
    // retracted by its caller.
    if (!atomic_load_explicit(&M.admit, memory_order_seq_cst)) {
        return;
    }
    if (!state_cas(ST_POSTED, ST_TAKEN)) {
        return;
    }
    M.stats.served++;
    M.reply_seq = M.call.seq;
    serve(&M.call);
    wipe(&M.call.target, sizeof M.call.target);
    // Publish the answer, unless core 1 gave up while the call ran. Then nobody
    // reads it, and the mailbox is freed here.
    if (!state_cas(ST_TAKEN, ST_DONE)) {
        // Core 1 abandoned the call (ST_ABANDONED): no reader is left, so free it.
        atomic_store_explicit(&M.state, ST_IDLE, memory_order_seq_cst);
    }
}

// Precondition: core 1 is stopped or makes no call while this runs (the VM
// end). Then no core 1 write can follow the wipe below.
bool znr_radio_dispatch_drop(void) {
    if (!state_cas(ST_POSTED, ST_IDLE)) {
        return false;
    }
    M.stats.dropped++;
    wipe(&M.call.target, sizeof M.call.target);
    return true;
}

// Closes admission, then drops a POSTED call. The store comes first, so a publish
// racing this call either is seen by its own re-check (and retracted) or is read
// here as POSTED (and dropped). A DONE answer is left alone.
bool znr_radio_dispatch_close(void) {
    atomic_store_explicit(&M.admit, false, memory_order_seq_cst);
    uint32_t st = atomic_load_explicit(&M.state, memory_order_seq_cst);
    if (st == ST_TAKEN || st == ST_ABANDONED) {
        return false; // only reachable inside poll, which core 0 is not running here
    }
    if (st == ST_POSTED && state_cas(ST_POSTED, ST_IDLE)) {
        M.stats.dropped++;
        wipe(&M.call.target, sizeof M.call.target);
    }
    return true;
}

// Waits, at most wait_ms on core 0's clock, until no core 1 caller is inside
// post. Core 0 does not wait for a call to be answered: a caller inside post after
// a close leaves at once, because its call was dropped or refused. False: a caller
// is still inside after the bound, and the caller must keep admission closed.
bool znr_radio_dispatch_wait_idle(uint32_t wait_ms) {
    uint32_t deadline = zrb_now_ms() + wait_ms;
    for (;;) {
        if (atomic_load_explicit(&M.inflight, memory_order_seq_cst) == 0) {
            return true;
        }
        if (time_reached(zrb_now_ms(), deadline)) {
            return false;
        }
        ZRD_RELAX();
    }
}

// Reopens admission once no caller is inside post and the mailbox is IDLE. The
// wait is bounded. The store of "open" is the last step, so the state checked
// above cannot change under a publish: a publish needs admission open.
bool znr_radio_dispatch_reopen(uint32_t wait_ms) {
    uint32_t deadline = zrb_now_ms() + wait_ms;
    for (;;) {
        if (atomic_load_explicit(&M.inflight, memory_order_seq_cst) == 0 &&
            atomic_load_explicit(&M.state, memory_order_seq_cst) == ST_IDLE) {
            atomic_store_explicit(&M.admit, true, memory_order_seq_cst);
            return true;
        }
        if (time_reached(zrb_now_ms(), deadline)) {
            return false;
        }
        ZRD_RELAX();
    }
}

znr_dispatch_stats_t znr_radio_dispatch_stats(void) {
    return M.stats;
}
