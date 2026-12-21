// SPDX-License-Identifier: Apache-2.0
//
// Core 0 dispatch of the radio service (plan row N88). See
// znet_radio_dispatch.h for the protocol, its states and the bounds.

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
    ST_POSTED, // core 1 wrote a call and waits
    ST_TAKEN,  // core 0 is running it
    ST_DONE,   // core 0 wrote the answer
    ST_CLOSED, // core 0 closed admission: no post is admitted until reopened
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
    volatile uint32_t state;
    uint32_t inflight;  // core 1 callers inside post (entry to exit); atomic
    uint32_t next_seq;  // core 1, while it owns the mailbox
    uint32_t reply_seq; // core 0: the sequence number of the answer in call
    zrd_call_t call;
    znr_dispatch_stats_t stats;
} M;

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

// Admission. The only transition into POSTED is a compare-and-swap from IDLE, so
// a close that moved the mailbox to CLOSED (znr_radio_dispatch_close) is final for
// every post that has not yet published its call. A post that loads anything but
// IDLE writes nothing into the mailbox.
static int post(zrd_call_t *c) {
    __atomic_add_fetch(&M.inflight, 1, __ATOMIC_SEQ_CST);
    int status = post_admitted(c);
    __atomic_sub_fetch(&M.inflight, 1, __ATOMIC_SEQ_CST);
    return status;
}

static int post_admitted(zrd_call_t *c) {
    if (__atomic_load_n(&M.state, __ATOMIC_ACQUIRE) != ST_IDLE) {
        M.stats.busy++;
        return ZNR_E_BUSY;
    }
    if (++M.next_seq == 0) {
        ++M.next_seq;
    }
    c->seq = M.next_seq;
    M.call = *c;
    uint32_t idle = ST_IDLE;
    if (!__atomic_compare_exchange_n(&M.state, &idle, ST_POSTED, false, __ATOMIC_ACQ_REL,
            __ATOMIC_ACQUIRE)) {
        M.stats.busy++; // closed between the load and the swap
        wipe(&M.call.target, sizeof M.call.target);
        return ZNR_E_BUSY;
    }
    M.stats.posted++;

    uint32_t deadline = zrb_now_ms() + ZRD_WAIT_MS;
    bool answered = false;
    for (;;) {
        uint32_t st = __atomic_load_n(&M.state, __ATOMIC_ACQUIRE);
        if (st == ST_DONE) {
            answered = true;
            break;
        }
        if (st == ST_IDLE || st == ST_CLOSED) {
            break; // core 0 dropped the call, or closed admission, before it ran
        }
        if (st == ST_POSTED && time_reached(zrb_now_ms(), deadline)) {
            uint32_t expected = ST_POSTED;
            if (__atomic_compare_exchange_n(&M.state, &expected, ST_IDLE, false, __ATOMIC_ACQ_REL,
                    __ATOMIC_ACQUIRE)) {
                M.stats.timeouts++; // core 0 will not take it now
                if (c->op == OP_OWNER_STOPPED || c->op == OP_FORCE_STOP || c->op == OP_RESET) {
                    M.stats.void_timeouts++; // the lifecycle call did not happen
                }
                break;
            }
            continue; // core 0 took it just now: wait for the answer
        }
        ZRD_RELAX();
    }

    int status = ZNR_E_BUSY;
    if (answered) {
        if (M.reply_seq == c->seq) {
            *c = M.call;
            status = ZNR_OK;
        } else {
            M.stats.stale++;
        }
        // Release DONE only. If core 0 closed admission meanwhile, CLOSED stays.
        uint32_t done = ST_DONE;
        __atomic_compare_exchange_n(&M.state, &done, ST_IDLE, false, __ATOMIC_ACQ_REL,
            __ATOMIC_ACQUIRE);
    }
    wipe(&M.call.target, sizeof M.call.target);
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
    uint32_t expected = ST_POSTED;
    if (!__atomic_compare_exchange_n(&M.state, &expected, ST_TAKEN, false, __ATOMIC_ACQ_REL,
            __ATOMIC_ACQUIRE)) {
        return;
    }
    M.stats.served++;
    M.reply_seq = M.call.seq;
    serve(&M.call);
    wipe(&M.call.target, sizeof M.call.target);
    __atomic_store_n(&M.state, ST_DONE, __ATOMIC_RELEASE);
}

// Precondition: core 1 is stopped or makes no call while this runs (the VM
// end). Then no core 1 write can follow the wipe below.
bool znr_radio_dispatch_drop(void) {
    uint32_t expected = ST_POSTED;
    if (!__atomic_compare_exchange_n(&M.state, &expected, ST_IDLE, false, __ATOMIC_ACQ_REL,
            __ATOMIC_ACQUIRE)) {
        return false;
    }
    M.stats.dropped++;
    wipe(&M.call.target, sizeof M.call.target);
    return true;
}

// Closes admission, then drops a posted call. Order matters: the state moves to
// CLOSED first, so a post racing this call either was admitted before (and is
// dropped here) or is refused. Core 0 only. Returns false only if the mailbox was
// TAKEN, which core 0 cannot observe outside serve(); the caller then fails closed.
bool znr_radio_dispatch_close(void) {
    for (;;) {
        uint32_t st = __atomic_load_n(&M.state, __ATOMIC_ACQUIRE);
        if (st == ST_CLOSED) {
            return true;
        }
        if (st == ST_TAKEN) {
            return false;
        }
        uint32_t expected = st;
        if (__atomic_compare_exchange_n(&M.state, &expected, ST_CLOSED, false, __ATOMIC_ACQ_REL,
                __ATOMIC_ACQUIRE)) {
            if (st == ST_POSTED) {
                M.stats.dropped++;
                wipe(&M.call.target, sizeof M.call.target);
            }
            return true;
        }
    }
}

// Waits, at most wait_ms on core 0's clock, until no core 1 caller is inside
// post. Core 0 does not wait for a call to be answered: a caller inside post after
// a close leaves at once. False: a caller is still inside (a contract breach or
// too slow), and the caller must keep admission closed.
bool znr_radio_dispatch_wait_idle(uint32_t wait_ms) {
    uint32_t deadline = zrb_now_ms() + wait_ms;
    for (;;) {
        if (__atomic_load_n(&M.inflight, __ATOMIC_SEQ_CST) == 0) {
            return true;
        }
        if (time_reached(zrb_now_ms(), deadline)) {
            return false;
        }
        ZRD_RELAX();
    }
}

// Reopens admission. Refused, and nothing changes, while a core 1 caller is
// inside post or the mailbox is not closed. Core 0 only, after a reset.
bool znr_radio_dispatch_reopen(void) {
    if (__atomic_load_n(&M.inflight, __ATOMIC_SEQ_CST) != 0) {
        return false;
    }
    uint32_t expected = ST_CLOSED;
    return __atomic_compare_exchange_n(&M.state, &expected, ST_IDLE, false, __ATOMIC_ACQ_REL,
        __ATOMIC_ACQUIRE);
}

znr_dispatch_stats_t znr_radio_dispatch_stats(void) {
    return M.stats;
}
