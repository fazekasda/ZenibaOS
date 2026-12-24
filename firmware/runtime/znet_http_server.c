// SPDX-License-Identifier: Apache-2.0
//
// The HTTP server binding of `znet` (task N68). znet_http_server.h describes
// the guest API, the service it needs, the threading contract and the caller
// duties.
//
// This file owns guest objects, the bounded per-peer streamed body and
// transmit buffers, the event queue and the transport adapter. All HTTP
// parsing, session fairness, deadlines, reply framing and stale-token rules
// are in firmware/src/net/ffi/http_server.rs and the N65 to N67 Rust modules.

#include <stddef.h>
#include <string.h>

#include "py/mperrno.h"
#include "py/obj.h"
#include "py/objlist.h"
#include "py/objstr.h"
#include "py/objtuple.h"
#include "py/runtime.h"

#include "net_abi.h"
#include "zeniba_ipc_py.h"
#include "zeniba_net_ops.h"
#include "zeniba_ops.h"
#include "znet_http_server.h"
#ifdef ZNET_WITH_WS
#include "znet_ws.h"
#endif

#ifdef ZNET_WITH_PORTAL
#include "znet_portal.h"
#endif

#if defined(ZNET_WITH_PORTAL) && !defined(ZNET_WITH_HTTP_SERVER)
#error "ZNET_WITH_PORTAL needs ZNET_WITH_HTTP_SERVER"
#endif

#ifdef ZNET_WITH_DISCOVERY
#include "znet_discovery.h"
#endif
// The Rust FFI records and functions, firmware/src/net/ffi/http_server.rs.
typedef struct {
    uint32_t kind, slot, generation, sequence, status, reason;
} znh_zevent_t;

typedef struct {
    uint32_t consumed, body_written;
    znh_zevent_t event;
} znh_zreceived_t;

typedef struct {
    uint32_t sent, end;
    znh_zevent_t event;
} znh_zsent_t;

typedef struct {
    uint32_t taken, end;
    znh_zevent_t event;
} znh_zwritten_t;

// One app header of reply(): its name and then its value in the header text.
typedef struct {
    uint32_t name_len, value_len;
} znh_zheader_t;

uint32_t znx_http_server_reset(void);
int32_t znx_http_server_open(uint32_t service, uint32_t class, uint32_t now, uint32_t *slot, uint32_t *generation);
int32_t znx_http_server_closed(uint32_t service, uint32_t slot, uint32_t generation);
int32_t znx_http_server_count(uint32_t service, uint32_t class);
int32_t znx_http_server_state(uint32_t service, uint32_t slot, uint32_t generation);
int32_t znx_http_server_receive(uint32_t service, uint32_t slot, uint32_t generation, uint32_t now,
    const uint8_t *input, uint32_t in_len, uint8_t *body_out, uint32_t body_cap, znh_zreceived_t *out);
int32_t znx_http_server_eof(uint32_t service, uint32_t slot, uint32_t generation, znh_zevent_t *out);
int32_t znx_http_server_expire(uint32_t service, uint32_t now, znh_zevent_t *out, uint32_t cap);
int32_t znx_http_server_reply(uint32_t service, uint32_t slot, uint32_t generation, uint32_t sequence,
    uint32_t status, const uint8_t *ctype, uint32_t ctype_len, const uint8_t *body, uint32_t body_len,
    uint32_t declared, uint32_t declared_length, uint32_t keep_alive,
    const znh_zheader_t *headers, uint32_t header_count, const uint8_t *header_text, uint32_t header_text_len);
int32_t znx_http_server_reply_location(uint32_t service, uint32_t slot, uint32_t generation, uint32_t sequence,
    uint32_t status, const uint8_t *location, uint32_t location_len, const uint8_t *ctype, uint32_t ctype_len,
    const uint8_t *body, uint32_t body_len, uint32_t keep_alive);
int32_t znx_http_server_write_body(uint32_t service, uint32_t slot, uint32_t generation, uint32_t sequence,
    uint32_t now, const uint8_t *data, uint32_t len, uint8_t *out, uint32_t out_cap, znh_zwritten_t *res);
int32_t znx_http_server_send(uint32_t service, uint32_t slot, uint32_t generation, uint32_t now,
    uint8_t *out, uint32_t cap, znh_zsent_t *res);
int32_t znx_http_server_method(uint32_t service, uint32_t slot, uint32_t generation, uint32_t sequence,
    uint8_t *out, uint32_t cap);
int32_t znx_http_server_path(uint32_t service, uint32_t slot, uint32_t generation, uint32_t sequence,
    uint8_t *out, uint32_t cap);
int32_t znx_http_server_header(uint32_t service, uint32_t slot, uint32_t generation, uint32_t sequence,
    const uint8_t *name, uint32_t name_len, uint8_t *out, uint32_t cap);

// Bounded per-peer transmit buffer. Guest calls append streamed body bytes
// here under the port lock; only znht_step() hands them to the transport.
#define ZNHT_TX_BUF 1024u
// Deferred listener closes waiting for core 0's znht_step().
#define ZNHT_PENDING_LISTENERS 32u

// Rooted server objects. The tab is fixed and matched by index and generation.
// An open server is NOT rooted here: the wrapper stays alive only through
// Python references. A slot is rooted while a queued REQUEST or CLOSED event
// still names its Server object.
MP_REGISTER_ROOT_POINTER(mp_obj_t znht_roots[ZNHT_MAX_SERVERS]);

typedef struct {
    mp_obj_base_t base;
    uint32_t service;
    uint32_t generation;
    uint32_t owner_generation;
    uint16_t port;
    uint8_t slot;        // owner slot
    uint8_t clients;
    uint8_t server_slot;
    bool open;
} http_server_t;

typedef struct {
    mp_obj_base_t base;
    uint32_t service;
    uint32_t server_generation;
    uint32_t owner_generation;
    uint32_t peer_generation;
    uint32_t sequence;
    uint8_t server_slot;
    uint8_t slot;        // owner slot
    uint8_t peer_slot;
    bool open;
} http_request_t;

typedef struct {
    bool used;
    uint32_t generation;
    bool close_pending;
    bool listener_open;
    uint32_t listener;
    http_server_t *obj;
} server_entry_t;

typedef struct {
    bool used;
    int8_t server_slot;
    uint32_t server_generation;
    uint8_t owner_slot;
    uint32_t owner_generation;
    uint32_t service;
    uint32_t conn;
    uint8_t peer_slot;
    uint32_t peer_generation;
    bool durable;
    uint32_t event_seq;
    uint32_t request_sequence;
    bool has_request;
    bool request_replied;
    bool request_declared;
    bool request_finished;
    uint32_t declared_left;
#ifdef ZNHT_ANSWER_MS
    uint32_t answer_ms; // the request's completion, or the app's last reply byte
#endif
    uint8_t in[ZNHT_READ_STEP];
    uint32_t in_len;
    uint8_t tx[ZNHT_TX_BUF];
    uint32_t tx_len;
    uint32_t tx_epoch;
    bool tx_inflight;
    bool io_inflight;
    bool close_requested;
    bool close_silent;
    bool head_sent;
    bool eof_pending;
    bool eof_sent;
    bool finish_after_tx;
    uint8_t body[ZNHT_BODY_BUF];
    uint32_t body_len;
    uint32_t body_read;
    bool body_done;
    bool read_waiting;
#ifdef ZNET_WITH_WS
    bool ws;
#endif
#ifdef ZNET_WITH_PORTAL
    bool portal_redirect;
    uint16_t portal_loc_len;
    uint8_t portal_loc[300];
#endif
} peer_t;

typedef struct {
    uint8_t kind;       // ZNHT_EVENT_*
    uint8_t owner_slot;
    uint32_t owner_generation;
    uint8_t server_slot;
    uint32_t server_generation;
    uint32_t service;
    uint8_t peer_slot;
    uint32_t peer_generation;
    uint32_t request_sequence;
} http_event_t;

typedef struct {
    http_event_t items[ZNHT_EVENTS_MAX];
    uint8_t head;
    uint8_t count;
    // Slots reserved for events popped by znht_append_events() and not yet
    // delivered or requeued. A concurrent push cannot take these slots, so a
    // failed record build can always requeue every popped event.
    uint8_t reserved;
} event_queue_t;

// Notifications collected under the port lock and delivered after unlock. They
// only call the Rust FFI (never the transport).
typedef struct {
    uint32_t service;
    uint8_t slot;
    uint32_t generation;
} notify_op_t;

typedef struct {
    notify_op_t notify[ZNHT_MAX_PEERS + ZNHT_MAX_SERVERS];
    uint8_t nn;
} ops_t;

typedef struct {
    const znht_transport_t *tr;
    void *ctx;
    uint32_t listener;
} pending_listener_op_t;

typedef struct {
    bool on;
    uint8_t slot;
    uint32_t generation;
} wake_t;

static const znht_transport_t *transport;
static void *transport_ctx;
static uint32_t service_gen;
static uint32_t last_now;
static uint32_t next_server_gen;
static server_entry_t servers[ZNHT_MAX_SERVERS];
static peer_t peers[ZNHT_MAX_PEERS];
static event_queue_t queues[ZO_SLOTS];
static uint8_t peer_cursor;
static uint8_t accept_cursor; // server that is asked first; core 0 only
static znht_stats_t stats;
static pending_listener_op_t pending_listeners[ZNHT_PENDING_LISTENERS];
static uint8_t pending_listener_head;
static uint8_t pending_listener_count;
// Listeners whose opening server entry was released while listen_open() ran
// and whose deferred close could not enter the full pending table. Retained
// until a step has room or a free server entry can hold them.
static pending_listener_op_t orphan_listeners[ZNHT_PENDING_LISTENERS];
static uint8_t orphan_listener_count;
static bool step_pending;
static bool listener_inflight;
static uint32_t listener_inflight_token;

static uint32_t lock_state(void) {
    return zno_port_lock();
}

static void unlock_state(uint32_t state) {
    zno_port_unlock(state);
}

static void wake_add(wake_t *wake, uint8_t slot, uint32_t generation) {
    if (slot >= ZO_SLOTS) {
        return;
    }
    if (!wake->on) {
        wake->on = true;
        wake->slot = slot;
        wake->generation = generation;
    }
}

static void ops_add_notify(ops_t *ops, uint32_t service, uint8_t slot, uint32_t generation) {
    if (ops == NULL || ops->nn >= ZNHT_MAX_PEERS + ZNHT_MAX_SERVERS) {
        return;
    }
    ops->notify[ops->nn].service = service;
    ops->notify[ops->nn].slot = slot;
    ops->notify[ops->nn].generation = generation;
    ops->nn++;
}

// Runs the collected session notifications. Never called with the port lock
// held. Transport callbacks are not run here: they are marshalled to core 0
// inside znht_step().
static void ops_finish(ops_t *ops) {
    if (ops == NULL) {
        return;
    }
    for (uint8_t i = 0; i < ops->nn; ++i) {
        const notify_op_t *op = &ops->notify[i];
        (void)znx_http_server_closed(op->service, op->slot, op->generation);
    }
    ops->nn = 0;
}

// Retains a listener whose entry is no longer ours when the deferred-close
// table is full: first in the orphan table, then in a free server entry.
static bool retain_orphan_listener_locked(const znht_transport_t *tr, void *ctx, uint32_t listener) {
    if (orphan_listener_count < ZNHT_PENDING_LISTENERS) {
        orphan_listeners[orphan_listener_count].tr = tr;
        orphan_listeners[orphan_listener_count].ctx = ctx;
        orphan_listeners[orphan_listener_count].listener = listener;
        orphan_listener_count++;
        return true;
    }
    for (uint8_t i = 0; i < ZNHT_MAX_SERVERS; ++i) {
        if (!servers[i].used) {
            servers[i].used = true;
            servers[i].generation = next_server_gen;
            servers[i].close_pending = false;
            servers[i].listener = listener;
            servers[i].listener_open = true;
            servers[i].obj = NULL;
            MP_STATE_VM(znht_roots)[i] = MP_OBJ_NULL;
            return true;
        }
    }
    return false;
}

static bool queue_listener_close_locked(const znht_transport_t *tr, void *ctx, uint32_t listener) {
    if (tr == NULL) {
        return true;
    }
    if (pending_listener_count >= ZNHT_PENDING_LISTENERS) {
        return false;
    }
    uint8_t at = (uint8_t)((pending_listener_head + pending_listener_count) %
        ZNHT_PENDING_LISTENERS);
    pending_listeners[at].tr = tr;
    pending_listeners[at].ctx = ctx;
    pending_listeners[at].listener = listener;
    pending_listener_count++;
    return true;
}

static void raise_ffi(int32_t rc) {
    switch (rc) {
        case ZNHT_E_STALE:
        case ZNHT_E_STATE:
        case ZNHT_E_INVAL:
            mp_raise_OSError(MP_EBADF);
        case ZNHT_E_FULL:
            mp_raise_OSError(MP_ENOMEM);
        case ZNHT_E_REPLY:
            mp_raise_ValueError(MP_ERROR_TEXT("invalid reply"));
        case ZNHT_E_OUTPUT:
            mp_raise_OSError(MP_EINVAL);
        default:
            mp_raise_OSError(MP_EIO);
    }
}

static bool current_instance(uint8_t *slot, uint32_t *generation) {
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        zi_port_bound(slot, generation);
        nlr_pop();
        return true;
    }
    return false;
}

static bool owner_ok(uint8_t slot, uint32_t generation) {
    uint8_t cur_slot;
    uint32_t cur_gen;
    return !current_instance(&cur_slot, &cur_gen) || (cur_slot == slot && cur_gen == generation);
}

static void signal_owner(uint8_t slot, uint32_t generation) {
    uint32_t handle;
    if (zno_watching(slot, generation, &handle)) {
        (void)zo_signal(handle);
    }
}

// ---- event queue ---------------------------------------------------------

#ifdef ZNHT_ANSWER_MS
static peer_t *peer_by_token_locked(uint32_t slot, uint32_t generation);
static void server_root_refresh_locked(uint8_t index);

// A request that was ended before the app took it stays queued. Drops those from
// a full queue, so that an app that takes no events for long loses no live one.
static void queue_drop_ended_locked(event_queue_t *q) {
    if (q->count + q->reserved < ZNHT_EVENTS_MAX) {
        return;
    }
    uint8_t kept = 0;
    for (uint8_t i = 0; i < q->count; ++i) {
        http_event_t ev = q->items[(q->head + i) % ZNHT_EVENTS_MAX];
        if (ev.kind == ZNHT_EVENT_REQUEST) {
            const peer_t *p = peer_by_token_locked(ev.peer_slot, ev.peer_generation);
            if (p == NULL || p->close_requested || !p->has_request ||
                p->request_sequence != ev.request_sequence) {
                continue;
            }
        }
        q->items[(q->head + kept++) % ZNHT_EVENTS_MAX] = ev;
    }
    q->count = kept;
    for (uint8_t i = 0; i < ZNHT_MAX_SERVERS; ++i) {
        server_root_refresh_locked(i);
    }
}
#endif

static bool queue_push_locked(const http_event_t *event) {
    if (event->owner_slot >= ZO_SLOTS) {
        return false;
    }
    event_queue_t *q = &queues[event->owner_slot];
#ifdef ZNHT_ANSWER_MS
    queue_drop_ended_locked(q);
#endif
    if (q->count + q->reserved >= ZNHT_EVENTS_MAX) {
        stats.events_dropped++;
        return false;
    }
    uint8_t at = (uint8_t)((q->head + q->count) % ZNHT_EVENTS_MAX);
    q->items[at] = *event;
    q->count++;
    return true;
}

static bool queue_pop_locked(uint8_t slot, http_event_t *out) {
    if (slot >= ZO_SLOTS) {
        return false;
    }
    event_queue_t *q = &queues[slot];
    if (q->count == 0) {
        return false;
    }
    *out = q->items[q->head];
    q->head = (uint8_t)((q->head + 1) % ZNHT_EVENTS_MAX);
    q->count--;
    return true;
}

static bool queue_requeue_front_locked(uint8_t slot, const http_event_t *event) {
    if (slot >= ZO_SLOTS) {
        return false;
    }
    event_queue_t *q = &queues[slot];
    if (q->reserved == 0 || q->count >= ZNHT_EVENTS_MAX) {
        return false;
    }
    q->head = (uint8_t)((q->head + ZNHT_EVENTS_MAX - 1u) % ZNHT_EVENTS_MAX);
    q->items[q->head] = *event;
    q->count++;
    q->reserved--;
    return true;
}

static void queue_release_reserved_locked(uint8_t slot) {
    if (slot < ZO_SLOTS && queues[slot].reserved > 0) {
        queues[slot].reserved--;
    }
}

static bool queue_has_locked(uint8_t slot) {
    return slot < ZO_SLOTS && queues[slot].count != 0;
}

static void queue_clear_locked(uint8_t slot) {
    if (slot >= ZO_SLOTS) {
        return;
    }
    memset(&queues[slot], 0, sizeof(queues[slot]));
}

// ---- peers ---------------------------------------------------------------

static peer_t *peer_by_token_locked(uint32_t slot, uint32_t generation) {
    if (slot >= ZNHT_MAX_PEERS) {
        return NULL;
    }
    peer_t *p = &peers[slot];
    if (!p->used || p->peer_generation != generation) {
        return NULL;
    }
    return p;
}

static peer_t *peer_by_conn_locked(uint32_t conn) {
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        if (peers[i].used && peers[i].conn == conn) {
            return &peers[i];
        }
    }
    return NULL;
}

// Marks a peer for close without calling the transport. The transport close
// runs on core 0 in znht_step() (step_drain_peer_closes) after any transport
// call for this token has returned. Guest objects of the peer are stale at
// once.
static void peer_request_abort_mode_locked(peer_t *p, bool ws_event) {
    if (!p->used || p->close_requested) {
        return;
    }
    p->close_requested = true;
#ifdef ZNET_WITH_WS
    if (p->ws) {
        (void)znws_peer_abort_locked(p->service, p->peer_slot, p->peer_generation,
            ws_event && !p->close_silent);
        p->ws = false;
    }
#else
    (void)ws_event;
#endif
    p->tx_len = 0;
    p->tx_epoch++;
    p->in_len = 0;
    p->body_len = 0;
    p->body_read = 0;
    p->body_done = false;
    p->read_waiting = false;
    p->has_request = false;
    p->request_replied = false;
    p->request_declared = false;
    p->request_finished = false;
    p->finish_after_tx = false;
    p->eof_pending = false;
    p->eof_sent = false;
    p->declared_left = 0;
    p->head_sent = false;
#ifdef ZNET_WITH_PORTAL
    p->portal_redirect = false;
    p->portal_loc_len = 0;
#endif
    step_pending = true;
}

static void peer_request_abort_locked(peer_t *p) {
    peer_request_abort_mode_locked(p, true);
}

// Frees the peer slot after the PCB is gone (transport close callback or the
// core 0 close routine). Never calls the transport.
static void peer_finalize_locked(peer_t *p, ops_t *ops) {
    if (!p->used) {
        return;
    }
    bool silent = p->close_silent;
#ifdef ZNET_WITH_WS
    if (p->ws) {
        (void)znws_peer_abort_locked(p->service, p->peer_slot, p->peer_generation, !silent);
        p->ws = false;
    }
#endif
    uint32_t svc = p->service;
    uint8_t slot = p->peer_slot;
    uint32_t gen = p->peer_generation;
    p->used = false;
    p->conn = 0;
    p->tx_len = 0;
    p->tx_epoch++;
    p->in_len = 0;
    p->body_len = 0;
    p->body_read = 0;
    p->body_done = false;
    p->read_waiting = false;
    p->has_request = false;
    p->request_replied = false;
    p->request_declared = false;
    p->request_finished = false;
    p->finish_after_tx = false;
    p->eof_pending = false;
    p->eof_sent = false;
    p->declared_left = 0;
    p->head_sent = false;
    p->io_inflight = false;
    p->tx_inflight = false;
    p->close_requested = false;
    p->close_silent = false;
#ifdef ZNET_WITH_PORTAL
    p->portal_redirect = false;
    p->portal_loc_len = 0;
#endif
    if (!silent) {
        stats.peers_closed++;
        if (svc != 0 && svc == service_gen) {
            ops_add_notify(ops, svc, slot, gen);
        }
    }
}

void znht_conn_closed(uint32_t conn) {
    ops_t ops;
    memset(&ops, 0, sizeof(ops));
    uint32_t s = lock_state();
    peer_t *p = peer_by_conn_locked(conn);
    if (p != NULL) {
        peer_finalize_locked(p, &ops);
    }
    unlock_state(s);
    ops_finish(&ops);
#ifdef ZNET_WITH_WS
    znws_deliver_signals();
#endif
}

typedef enum {
    TX_EMPTY = 0,
    TX_PENDING = 1,
    TX_GONE = 2,
} tx_result_t;

// Sends one retained chunk of p->tx. Called only from znht_step(); the port
// lock is dropped around tr->send so a transport callback can re-enter guest
// code safely. The per-peer tx_epoch/in-flight marker detects a concurrent
// append or abort, and took is never subtracted past tx_len. Sets *blocked
// when the transport accepted nothing (WOULD_BLOCK or 0).
static tx_result_t peer_tx_flush(uint8_t pslot, uint32_t pgen, bool *blocked) {
    uint8_t buf[ZNHT_READ_STEP];
    uint32_t snapshot_len;
    uint32_t epoch;
    uint32_t conn;
    const znht_transport_t *tr;
    void *ctx;
    if (blocked != NULL) {
        *blocked = false;
    }
    uint32_t s = lock_state();
    peer_t *p = peer_by_token_locked(pslot, pgen);
    if (p == NULL || !p->used) {
        unlock_state(s);
        return TX_GONE;
    }
    if (p->close_requested) {
        unlock_state(s);
        return TX_GONE;
    }
    if (p->tx_len == 0) {
        unlock_state(s);
        return TX_EMPTY;
    }
    if (p->tx_inflight || p->io_inflight) {
        unlock_state(s);
        return TX_PENDING;
    }
    if (transport == NULL) {
        peer_request_abort_locked(p);
        unlock_state(s);
        return TX_GONE;
    }
    snapshot_len = p->tx_len > ZNHT_READ_STEP ? ZNHT_READ_STEP : p->tx_len;
    conn = p->conn;
    tr = transport;
    ctx = transport_ctx;
    epoch = p->tx_epoch;
    memcpy(buf, p->tx, snapshot_len);
    p->tx_inflight = true;
    p->io_inflight = true;
    unlock_state(s);

    int32_t n = tr->send(ctx, conn, buf, snapshot_len);

    s = lock_state();
    p = peer_by_token_locked(pslot, pgen);
    if (p == NULL) {
        unlock_state(s);
        return TX_GONE;
    }
    p->tx_inflight = false;
    p->io_inflight = false;
    if (n == ZNHT_T_WOULD_BLOCK || n == 0) {
        if (blocked != NULL) {
            *blocked = true;
        }
        unlock_state(s);
        return p->close_requested ? TX_GONE : TX_PENDING;
    }
    if (n < 0) {
        if (!p->close_requested) {
            stats.bad_result++;
            peer_request_abort_locked(p);
        }
        unlock_state(s);
        return TX_GONE;
    }
    if ((uint32_t)n > snapshot_len) {
        stats.bad_result++;
        peer_request_abort_locked(p);
        unlock_state(s);
        return TX_GONE;
    }
    uint32_t took = (uint32_t)n;
    if (p->tx_epoch != epoch) {
        // Abort/finalise reset the buffer and bumped its epoch while the send
        // was in flight. The result belongs to the old buffer: discard it.
        // Appends only grow tx_len and leave the sent prefix intact, so they
        // keep the same epoch and pass the took <= tx_len guard below.
        unlock_state(s);
        return TX_GONE;
    }
    if (took > p->tx_len) {
        stats.bad_result++;
        peer_request_abort_locked(p);
        unlock_state(s);
        return TX_GONE;
    }
    if (took > 0) {
        if (took < p->tx_len) {
            memmove(p->tx, p->tx + took, p->tx_len - took);
        }
        p->tx_len -= took;
        p->tx_epoch++;
    }
    if (p->tx_len == 0 && p->finish_after_tx) {
        peer_request_abort_locked(p);
        unlock_state(s);
        return TX_GONE;
    }
    tx_result_t result = p->tx_len == 0 ? TX_EMPTY : TX_PENDING;
    unlock_state(s);
    return result;
}

// ---- server lifetime -----------------------------------------------------

static void release_server_entry_locked(uint8_t index) {
    if (index >= ZNHT_MAX_SERVERS) {
        return;
    }
    server_entry_t *entry = &servers[index];
    if (entry->listener_open) {
        if (!queue_listener_close_locked(transport, transport_ctx, entry->listener)) {
            // The deferred close table is full: retain the listener token in
            // the entry (with no wrapper or pending event) until a step can
            // queue it, instead of dropping the close and leaking it.
            entry->obj = NULL;
            entry->close_pending = false;
            MP_STATE_VM(znht_roots)[index] = MP_OBJ_NULL;
            step_pending = true;
            return;
        }
        entry->listener_open = false;
        entry->listener = 0;
    }
    entry->used = false;
    entry->close_pending = false;
    entry->listener_open = false;
    entry->listener = 0;
    entry->obj = NULL;
    MP_STATE_VM(znht_roots)[index] = MP_OBJ_NULL;
}

// Roots an open Server wrapper only while a queued event still references it.
static void server_root_refresh_locked(uint8_t index) {
    if (index >= ZNHT_MAX_SERVERS) {
        return;
    }
    server_entry_t *entry = &servers[index];
    mp_obj_t root = MP_OBJ_NULL;
    if (entry->used && entry->obj != NULL && entry->obj->open) {
        for (uint8_t slot = 0; slot < ZO_SLOTS && root == MP_OBJ_NULL; ++slot) {
            event_queue_t *q = &queues[slot];
            for (uint8_t i = 0; i < q->count; ++i) {
                const http_event_t *ev = &q->items[(q->head + i) % ZNHT_EVENTS_MAX];
                if (ev->server_slot == index && ev->server_generation == entry->generation &&
                    (ev->kind == ZNHT_EVENT_REQUEST || ev->kind == ZNHT_EVENT_CLOSED)) {
                    root = MP_OBJ_FROM_PTR(entry->obj);
                    break;
                }
            }
        }
    } else if (entry->used && entry->obj != NULL && entry->close_pending) {
        for (uint8_t slot = 0; slot < ZO_SLOTS && root == MP_OBJ_NULL; ++slot) {
            event_queue_t *q = &queues[slot];
            for (uint8_t i = 0; i < q->count; ++i) {
                const http_event_t *ev = &q->items[(q->head + i) % ZNHT_EVENTS_MAX];
                if (ev->server_slot == index && ev->server_generation == entry->generation &&
                    ev->kind == ZNHT_EVENT_CLOSED) {
                    root = MP_OBJ_FROM_PTR(entry->obj);
                    break;
                }
            }
        }
    }
    MP_STATE_VM(znht_roots)[index] = root;
}

static void server_close_locked(http_server_t *self, bool emit_closed, wake_t *wake) {
    if (!self->open) {
        return;
    }
    self->open = false;
#ifdef ZNET_WITH_DISCOVERY
    znd_server_closed_locked(self->server_slot, self->generation);
#endif
#ifdef ZNET_WITH_PORTAL
    znpt_server_closed(self->server_slot, self->generation);
#endif
    uint8_t index = self->server_slot;
    server_entry_t *entry = index < ZNHT_MAX_SERVERS ? &servers[index] : NULL;
    if (entry != NULL && entry->used && entry->generation == self->generation &&
        entry->listener_open) {
        if (queue_listener_close_locked(transport, transport_ctx, entry->listener)) {
            entry->listener_open = false;
            entry->listener = 0;
        }
    }
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        peer_t *p = &peers[i];
        if (p->used && p->server_slot == (int8_t)self->server_slot &&
            p->server_generation == self->generation) {
            peer_request_abort_mode_locked(p, emit_closed);
        }
    }
    stats.servers_closed++;
    step_pending = true;
    if (entry != NULL && entry->used && entry->generation == self->generation) {
        if (emit_closed) {
            http_event_t ev;
            memset(&ev, 0, sizeof(ev));
            ev.kind = ZNHT_EVENT_CLOSED;
            ev.owner_slot = self->slot;
            ev.owner_generation = self->owner_generation;
            ev.server_slot = index;
            ev.server_generation = self->generation;
            ev.service = self->service;
            if (queue_push_locked(&ev)) {
                entry->close_pending = true;
                server_root_refresh_locked(index);
                wake_add(wake, self->slot, self->owner_generation);
                return;
            }
        }
        release_server_entry_locked(index);
    }
}

// ---- guest objects -------------------------------------------------------

static void server_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest);
static mp_obj_t server_close(mp_obj_t self_in);
static mp_obj_t server_del(mp_obj_t self_in);
static mp_obj_t server_enter(mp_obj_t self_in);
static mp_obj_t server_exit(size_t n_args, const mp_obj_t *args);
static const mp_obj_fun_builtin_fixed_t server_close_obj;
static const mp_obj_fun_builtin_fixed_t server_del_obj;
static const mp_obj_fun_builtin_fixed_t server_enter_obj;
static const mp_obj_fun_builtin_var_t server_exit_obj;

static const mp_rom_map_elem_t server_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___del__), MP_ROM_PTR(&server_del_obj) },
    { MP_ROM_QSTR(MP_QSTR___enter__), MP_ROM_PTR(&server_enter_obj) },
    { MP_ROM_QSTR(MP_QSTR___exit__), MP_ROM_PTR(&server_exit_obj) },
    { MP_ROM_QSTR(MP_QSTR_close), MP_ROM_PTR(&server_close_obj) },
#ifdef ZNET_WITH_DISCOVERY
    { MP_ROM_QSTR(MP_QSTR_advertise), MP_ROM_PTR(&znd_server_advertise_obj) },
    { MP_ROM_QSTR(MP_QSTR_withdraw), MP_ROM_PTR(&znd_server_withdraw_obj) },
#endif
#ifdef ZNET_WITH_PORTAL
    { MP_ROM_QSTR(MP_QSTR_portal), MP_ROM_PTR(&znpt_server_portal_obj) },
#endif
};
static MP_DEFINE_CONST_DICT(server_locals, server_locals_table);

static MP_DEFINE_CONST_OBJ_TYPE(
    znht_server_type,
    MP_QSTR_Server,
    MP_TYPE_FLAG_NONE,
    attr, server_attr,
    locals_dict, &server_locals
    );

static void request_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest);
static mp_obj_t request_header(size_t n_args, const mp_obj_t *args);
static mp_obj_t request_readinto(size_t n_args, const mp_obj_t *args);
static mp_obj_t request_reply(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args);
static mp_obj_t request_write(mp_obj_t self_in, mp_obj_t data);
static mp_obj_t request_close(mp_obj_t self_in);
static mp_obj_t request_del(mp_obj_t self_in);
static const mp_obj_fun_builtin_var_t request_header_obj;
static const mp_obj_fun_builtin_var_t request_readinto_obj;
static const mp_obj_fun_builtin_var_t request_reply_obj;
static const mp_obj_fun_builtin_fixed_t request_write_obj;
static const mp_obj_fun_builtin_fixed_t request_close_obj;
static const mp_obj_fun_builtin_fixed_t request_del_obj;

static const mp_rom_map_elem_t request_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___del__), MP_ROM_PTR(&request_del_obj) },
    { MP_ROM_QSTR(MP_QSTR_header), MP_ROM_PTR(&request_header_obj) },
    { MP_ROM_QSTR(MP_QSTR_readinto), MP_ROM_PTR(&request_readinto_obj) },
    { MP_ROM_QSTR(MP_QSTR_reply), MP_ROM_PTR(&request_reply_obj) },
    { MP_ROM_QSTR(MP_QSTR_write), MP_ROM_PTR(&request_write_obj) },
    { MP_ROM_QSTR(MP_QSTR_close), MP_ROM_PTR(&request_close_obj) },
#ifdef ZNET_WITH_WS
    { MP_ROM_QSTR(MP_QSTR_upgrade_websocket), MP_ROM_PTR(&znws_request_upgrade_obj) },
#endif
};
static MP_DEFINE_CONST_DICT(request_locals, request_locals_table);

static MP_DEFINE_CONST_OBJ_TYPE(
    znht_request_type,
    MP_QSTR_Request,
    MP_TYPE_FLAG_NONE,
    attr, request_attr,
    locals_dict, &request_locals
    );

static http_server_t *server_ptr(mp_obj_t obj) {
    return MP_OBJ_TO_PTR(obj);
}

#ifdef ZNET_WITH_DISCOVERY
// N76: snapshot of a Server wrapper for znet_discovery.c. The caller holds
// zno_port_lock(), so validation and the following reservation share one
// section.
bool znd_server_ref_locked(mp_obj_t obj, znd_server_ref_t *out) {
    if (out == NULL || !mp_obj_is_type(obj, &znht_server_type)) {
        return false;
    }
    http_server_t *self = server_ptr(obj);
    out->open = self->open;
    out->slot = self->slot;
    out->owner_generation = self->owner_generation;
    out->port = self->port;
    out->server_slot = self->server_slot;
    out->server_generation = self->generation;
    out->owned = owner_ok(self->slot, self->owner_generation);
    out->listener_open = false;
    out->listener = 0;
    if (self->server_slot < ZNHT_MAX_SERVERS) {
        server_entry_t *entry = &servers[self->server_slot];
        if (entry->used && entry->generation == self->generation) {
            out->listener_open = entry->listener_open;
            out->listener = entry->listener;
        }
    }
    return true;
}
#endif

bool znht_server_query_locked(mp_obj_t obj, znht_server_info_t *out, bool *owned) {
    if (out == NULL) {
        return false;
    }
    http_server_t *self = server_ptr(obj);
    out->open = self->open;
    out->slot = self->slot;
    out->owner_generation = self->owner_generation;
    out->port = self->port;
    out->server_slot = self->server_slot;
    out->server_generation = self->generation;
    if (owned != NULL) {
        uint8_t cur_slot = 0;
        uint32_t cur_gen = 0;
        *owned = current_instance(&cur_slot, &cur_gen) && cur_slot == self->slot &&
                 cur_gen == self->owner_generation;
    }
    return true;
}

bool znht_server_info(mp_obj_t obj, znht_server_info_t *out) {
    uint32_t s = lock_state();
    bool ok = znht_server_query_locked(obj, out, NULL);
    unlock_state(s);
    return ok;
}

bool znht_server_caller_owns(mp_obj_t obj) {
    znht_server_info_t info;
    bool owned = false;
    uint32_t s = lock_state();
    bool ok = znht_server_query_locked(obj, &info, &owned);
    unlock_state(s);
    return ok && owned;
}

bool znht_server_live_locked(uint8_t server_slot, uint32_t server_generation,
                             uint8_t owner_slot, uint32_t owner_generation) {
    if (server_slot >= ZNHT_MAX_SERVERS) {
        return false;
    }
    server_entry_t *entry = &servers[server_slot];
    if (!entry->used || entry->generation != server_generation || entry->obj == NULL) {
        return false;
    }
    http_server_t *self = entry->obj;
    return self->open && self->service == service_gen && self->server_slot == server_slot &&
           self->generation == server_generation && self->slot == owner_slot &&
           self->owner_generation == owner_generation;
}

// ---- server methods ------------------------------------------------------

static void server_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest) {
    if (dest[0] != MP_OBJ_NULL) {
        return;
    }
    http_server_t *self = server_ptr(self_in);
    uint32_t s = lock_state();
    uint16_t port = self->port;
    uint8_t clients = self->clients;
#ifdef ZNET_WITH_DISCOVERY
    uint8_t server_slot = self->server_slot;
    uint32_t server_generation = self->generation;
#endif
    bool open = self->open;
    unlock_state(s);
    switch (attr) {
        case MP_QSTR_port:
            dest[0] = MP_OBJ_NEW_SMALL_INT(port);
            return;
        case MP_QSTR_clients:
            dest[0] = MP_OBJ_NEW_SMALL_INT(clients);
            return;
        case MP_QSTR_closed:
            dest[0] = mp_obj_new_bool(!open);
            return;
#ifdef ZNET_WITH_DISCOVERY
        case MP_QSTR_advertisement:
            dest[0] = znd_server_advertisement(server_slot, server_generation);
            return;
#endif
        default:
            dest[1] = MP_OBJ_SENTINEL;
            return;
    }
}

static mp_obj_t server_close(mp_obj_t self_in) {
    http_server_t *self = server_ptr(self_in);
    if (!owner_ok(self->slot, self->owner_generation)) {
        mp_raise_OSError(MP_EBADF);
    }
    wake_t wake;
    memset(&wake, 0, sizeof(wake));
    uint32_t s = lock_state();
    ZNHT_TEST_MUTATION(ZNHT_TEST_MUT_SERVER_CLOSE);
    server_close_locked(self, true, &wake);
    unlock_state(s);
    if (wake.on) {
        signal_owner(wake.slot, wake.generation);
    }
#ifdef ZNET_WITH_DISCOVERY
    znd_step();
#endif
#ifdef ZNET_WITH_WS
    znws_deliver_signals();
#endif
#ifdef ZNET_WITH_PORTAL
    znpt_step();
#endif
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(server_close_obj, server_close);

static mp_obj_t server_del(mp_obj_t self_in) {
    http_server_t *self = server_ptr(self_in);
    uint32_t s = lock_state();
    ZNHT_TEST_MUTATION(ZNHT_TEST_MUT_SERVER_FINALISER);
    server_close_locked(self, false, NULL);
    unlock_state(s);
#ifdef ZNET_WITH_PORTAL
    znpt_step();
#endif
#ifdef ZNET_WITH_DISCOVERY
    znd_step();
#endif
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(server_del_obj, server_del);

static mp_obj_t server_enter(mp_obj_t self_in) {
    return self_in;
}
static MP_DEFINE_CONST_FUN_OBJ_1(server_enter_obj, server_enter);

static mp_obj_t server_exit(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    return server_close(args[0]);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(server_exit_obj, 1, 4, server_exit);

// ---- request validation --------------------------------------------------

enum {
    REQ_NORMAL = 0,
    REQ_WRITE = 1,
    REQ_CLOSE = 2,
};

// The peer behind a live request, or NULL. Called with the port lock held.
// REQ_WRITE permits only length-declared streaming writes after reply().
// REQ_CLOSE also permits a live length-declared reply so a failed stream can
// be aborted; a one-shot replied request stays until its reply drains.
static peer_t *request_peer_locked(http_request_t *self, int mode) {
    if (!self->open || self->service != service_gen || self->server_slot >= ZNHT_MAX_SERVERS) {
        return NULL;
    }
    server_entry_t *entry = &servers[self->server_slot];
    if (!entry->used || entry->generation != self->server_generation || entry->obj == NULL ||
        !entry->obj->open) {
        return NULL;
    }
    peer_t *p = peer_by_token_locked(self->peer_slot, self->peer_generation);
    if (p == NULL || p->close_requested || !p->has_request || p->service != self->service ||
        p->server_slot != (int8_t)self->server_slot || p->server_generation != self->server_generation ||
        p->request_sequence != self->sequence) {
        return NULL;
    }
    if (mode == REQ_WRITE) {
        if (!p->request_replied || !p->request_declared || p->request_finished) {
            return NULL;
        }
    } else if (mode == REQ_CLOSE) {
        if (p->request_finished) {
            return NULL;
        }
        if (p->request_replied && !p->request_declared) {
            return NULL;
        }
    } else if (p->request_replied || p->request_finished) {
        return NULL;
    }
    return p;
}

static bool request_owner_ok(http_request_t *self) {
    return owner_ok(self->slot, self->owner_generation);
}

#ifdef ZNET_WITH_WS
// ---- WebSocket upgrade hooks (znet_ws.c, plan row N72) -------------------

bool znht_ws_request_owner_ok(mp_obj_t request) {
    return request_owner_ok(MP_OBJ_TO_PTR(request));
}

// Called with the port lock held: validates a live unreplied request and
// returns the tokens of its HTTP peer slot.
bool znht_ws_request_key_locked(mp_obj_t request, znht_request_key_t *out) {
    http_request_t *self = MP_OBJ_TO_PTR(request);
    peer_t *p = request_peer_locked(self, REQ_NORMAL);
    if (p == NULL) {
        return false;
    }
    out->service = service_gen;
    out->sequence = self->sequence;
    out->owner_slot = self->slot;
    out->owner_generation = self->owner_generation;
    out->server_slot = self->server_slot;
    out->server_generation = self->server_generation;
    out->peer_slot = self->peer_slot;
    out->peer_generation = self->peer_generation;
    return true;
}

// Called with the port lock held: moves the SAME HTTP peer into WebSocket mode
// on accept, or queues the refusal reply and closes after it. The Request
// becomes stale either way; p->in keeps any bytes already read after the head.
bool znht_ws_request_commit_locked(mp_obj_t request, const uint8_t *reply, uint32_t reply_len,
    bool accepted) {
    http_request_t *self = MP_OBJ_TO_PTR(request);
    peer_t *p = request_peer_locked(self, REQ_NORMAL);
    if (p == NULL || reply_len > ZNHT_TX_BUF) {
        return false;
    }
    memcpy(p->tx, reply, reply_len);
    p->tx_len = reply_len;
    p->tx_epoch++;
    p->has_request = false;
    p->request_replied = true;
    p->request_finished = true;
    p->request_declared = false;
    p->declared_left = 0;
    p->finish_after_tx = !accepted;
    p->head_sent = false;
    p->read_waiting = false;
    p->body_len = 0;
    p->body_read = 0;
    p->body_done = false;
    p->ws = accepted;
    step_pending = true;
    return true;
}

uint32_t znht_ws_now_locked(void) {
    return last_now;
}

// Called with the port lock held from a guest finaliser or teardown helper.
bool znht_ws_peer_abort_request_locked(uint32_t service, uint8_t peer_slot,
    uint32_t peer_generation, bool emit_closed) {
    peer_t *p = peer_by_token_locked(peer_slot, peer_generation);
    if (p == NULL || p->service != service || p->close_requested || !p->ws) {
        return false;
    }
    peer_request_abort_mode_locked(p, emit_closed);
    return true;
}
#endif

static mp_obj_t request_str_field(http_request_t *self, bool path) {
    if (!request_owner_ok(self)) {
        mp_raise_OSError(MP_EBADF);
    }
    uint8_t buf[260];
    int32_t n;
    uint32_t s = lock_state();
    peer_t *p = request_peer_locked(self, REQ_NORMAL);
    if (p == NULL) {
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    n = path
        ? znx_http_server_path(service_gen, self->peer_slot, self->peer_generation, self->sequence, buf,
              (uint32_t)sizeof(buf))
        : znx_http_server_method(service_gen, self->peer_slot, self->peer_generation, self->sequence, buf,
              (uint32_t)sizeof(buf));
    unlock_state(s);
    if (n < 0) {
        raise_ffi(n);
    }
    return mp_obj_new_str((const char *)buf, (size_t)n);
}

static void request_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest) {
    if (dest[0] != MP_OBJ_NULL) {
        return;
    }
    http_request_t *self = MP_OBJ_TO_PTR(self_in);
    if (attr == MP_QSTR_method) {
        dest[0] = request_str_field(self, false);
        return;
    }
    if (attr == MP_QSTR_path) {
        dest[0] = request_str_field(self, true);
        return;
    }
    dest[1] = MP_OBJ_SENTINEL;
}

static void text_arg(mp_obj_t o, const uint8_t **p, size_t *len) {
    if (!mp_obj_is_str_or_bytes(o)) {
        mp_raise_TypeError(MP_ERROR_TEXT("str or bytes expected"));
    }
    GET_STR_DATA_LEN(o, data, n);
    *p = data;
    *len = n;
}

static mp_obj_t request_header(size_t n_args, const mp_obj_t *args) {
    http_request_t *self = MP_OBJ_TO_PTR(args[0]);
    if (!request_owner_ok(self)) {
        mp_raise_OSError(MP_EBADF);
    }
    uint32_t s = lock_state();
    peer_t *p = request_peer_locked(self, REQ_NORMAL);
    unlock_state(s);
    if (p == NULL) {
        mp_raise_OSError(MP_EBADF);
    }
    const uint8_t *name;
    size_t name_len;
    text_arg(args[1], &name, &name_len);
    mp_obj_t fallback = n_args > 2 ? args[2] : mp_const_none;
    uint8_t buf[2048];
    s = lock_state();
    p = request_peer_locked(self, REQ_NORMAL);
    if (p == NULL) {
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    int32_t n = znx_http_server_header(service_gen, self->peer_slot, self->peer_generation,
        self->sequence, name, (uint32_t)name_len, buf, (uint32_t)sizeof(buf));
    unlock_state(s);
    if (n == ZNHT_E_NOTFOUND) {
        return fallback;
    }
    if (n < 0) {
        raise_ffi(n);
    }
    return mp_obj_new_str((const char *)buf, (size_t)n);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(request_header_obj, 2, 3, request_header);

static mp_obj_t request_readinto(size_t n_args, const mp_obj_t *args) {
    http_request_t *self = MP_OBJ_TO_PTR(args[0]);
    if (!request_owner_ok(self)) {
        mp_raise_OSError(MP_EBADF);
    }
    uint32_t s = lock_state();
    peer_t *p = request_peer_locked(self, REQ_NORMAL);
    unlock_state(s);
    if (p == NULL) {
        mp_raise_OSError(MP_EBADF);
    }
    mp_buffer_info_t buf;
    mp_get_buffer_raise(args[1], &buf, MP_BUFFER_WRITE);
    size_t cap = buf.len;
    if (n_args > 2) {
        mp_int_t n = mp_obj_get_int(args[2]);
        if (n < 0) {
            mp_raise_ValueError(MP_ERROR_TEXT("negative length"));
        }
        if ((size_t)n < cap) {
            cap = (size_t)n;
        }
    }
    uint32_t value = 0;
    bool none = false;
    s = lock_state();
    ZNHT_TEST_MUTATION(ZNHT_TEST_MUT_READINTO);
    p = request_peer_locked(self, REQ_NORMAL);
    if (p == NULL) {
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    if (p->body_len > 0) {
        if (cap == 0) {
            none = true;
            step_pending = true;
        } else {
            uint32_t take = p->body_len < (uint32_t)cap ? p->body_len : (uint32_t)cap;
            memcpy(buf.buf, p->body, take);
            p->body_read += take;
            if (p->body_read >= p->body_len) {
                p->body_len = 0;
                p->body_read = 0;
            } else if (p->body_read > 0) {
                memmove(p->body, p->body + p->body_read, p->body_len - p->body_read);
                p->body_len -= p->body_read;
                p->body_read = 0;
            }
            value = take;
            step_pending = true;
        }
    } else if (p->body_done) {
        value = 0;
    } else {
        p->read_waiting = true;
        none = true;
        step_pending = true;
    }
    unlock_state(s);
    if (none) {
        return mp_const_none;
    }
    return mp_obj_new_int_from_uint(value);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(request_readinto_obj, 2, 3, request_readinto);

static bool is_pair_sequence(mp_obj_t o) {
    return mp_obj_is_type(o, &mp_type_tuple) || mp_obj_is_type(o, &mp_type_list);
}

// Copies the headers of reply() into `fields` and `text` and returns their
// number. It reads every item once, since a list can change between two reads.
// The names and values themselves are checked by the Rust reply rules.
static uint32_t reply_headers(mp_obj_t headers, znh_zheader_t *fields, uint8_t *text,
    uint32_t *text_len) {
    if (!is_pair_sequence(headers)) {
        mp_raise_TypeError(MP_ERROR_TEXT("headers must be a tuple or list"));
    }
    size_t count;
    mp_obj_t *items;
    mp_obj_get_array(headers, &count, &items);
    if (count > ZNHT_APP_HEADERS_MAX) {
        mp_raise_ValueError(MP_ERROR_TEXT("too many headers"));
    }
    uint32_t used = 0;
    for (size_t i = 0; i < count; ++i) {
        mp_obj_t pair = items[i];
        if (!is_pair_sequence(pair)) {
            mp_raise_TypeError(MP_ERROR_TEXT("header must be a (name, value) pair"));
        }
        size_t n;
        mp_obj_t *kv;
        mp_obj_get_array(pair, &n, &kv);
        if (n != 2) {
            mp_raise_ValueError(MP_ERROR_TEXT("header must be a (name, value) pair"));
        }
        mp_obj_t name = kv[0];
        mp_obj_t value = kv[1];
        if (!mp_obj_is_str(name) || !mp_obj_is_str(value)) {
            mp_raise_TypeError(MP_ERROR_TEXT("header name and value must be str"));
        }
        GET_STR_DATA_LEN(name, name_data, name_len);
        GET_STR_DATA_LEN(value, value_data, value_len);
        size_t room = ZNHT_APP_HEADER_BYTES - used;
        if (name_len > room || value_len > room - name_len) {
            mp_raise_ValueError(MP_ERROR_TEXT("headers too long"));
        }
        memcpy(&text[used], name_data, name_len);
        memcpy(&text[used + name_len], value_data, value_len);
        fields[i].name_len = (uint32_t)name_len;
        fields[i].value_len = (uint32_t)value_len;
        used += (uint32_t)(name_len + value_len);
    }
    *text_len = used;
    return (uint32_t)count;
}

static mp_obj_t request_reply(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum { ARG_status, ARG_body, ARG_content_type, ARG_length, ARG_keep_alive, ARG_headers };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_status, MP_ARG_REQUIRED | MP_ARG_INT, { .u_int = -1 } },
        { MP_QSTR_body, MP_ARG_OBJ, { .u_obj = MP_OBJ_FROM_PTR(&mp_const_empty_bytes_obj) } },
        { MP_QSTR_content_type, MP_ARG_KW_ONLY | MP_ARG_OBJ, { .u_obj = mp_const_none } },
        { MP_QSTR_length, MP_ARG_KW_ONLY | MP_ARG_OBJ, { .u_obj = mp_const_none } },
        { MP_QSTR_keep_alive, MP_ARG_KW_ONLY | MP_ARG_BOOL, { .u_bool = false } },
        { MP_QSTR_headers, MP_ARG_KW_ONLY | MP_ARG_OBJ, { .u_obj = MP_OBJ_FROM_PTR(&mp_const_empty_tuple_obj) } },
    };
    mp_arg_val_t a[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args - 1, pos_args + 1, kw_args, MP_ARRAY_SIZE(allowed), allowed, a);
    http_request_t *self = MP_OBJ_TO_PTR(pos_args[0]);
    if (!request_owner_ok(self)) {
        mp_raise_OSError(MP_EBADF);
    }
    uint32_t s = lock_state();
    peer_t *p = request_peer_locked(self, REQ_NORMAL);
    unlock_state(s);
    if (p == NULL) {
        mp_raise_OSError(MP_EBADF);
    }

    mp_buffer_info_t body;
    mp_get_buffer_raise(a[ARG_body].u_obj, &body, MP_BUFFER_READ);
    bool declared = a[ARG_length].u_obj != mp_const_none;
    uint32_t declared_length = 0;
    if (declared) {
        mp_int_t len = mp_obj_get_int(a[ARG_length].u_obj);
        if (len < 0 || (uint64_t)len > UINT32_MAX) {
            mp_raise_ValueError(MP_ERROR_TEXT("length out of range"));
        }
        declared_length = (uint32_t)len;
        if (body.len != 0) {
            mp_raise_ValueError(MP_ERROR_TEXT("length reply takes no body"));
        }
    } else if (body.len > ZNHT_REPLY_MAX) {
        mp_raise_ValueError(MP_ERROR_TEXT("body over one-shot limit"));
    }
    const uint8_t *ctype = NULL;
    size_t ctype_len = 0;
    if (a[ARG_content_type].u_obj != mp_const_none) {
        text_arg(a[ARG_content_type].u_obj, &ctype, &ctype_len);
        if (ctype_len == 0) {
            mp_raise_ValueError(MP_ERROR_TEXT("empty content type"));
        }
    }
    mp_int_t status = a[ARG_status].u_int;
    if (status < 0 || status > 65535) {
        mp_raise_ValueError(MP_ERROR_TEXT("status out of range"));
    }
    znh_zheader_t fields[ZNHT_APP_HEADERS_MAX];
    uint8_t header_text[ZNHT_APP_HEADER_BYTES];
    uint32_t header_text_len = 0;
    uint32_t header_count = reply_headers(a[ARG_headers].u_obj, fields, header_text, &header_text_len);
    s = lock_state();
    ZNHT_TEST_MUTATION(ZNHT_TEST_MUT_REPLY);
    p = request_peer_locked(self, REQ_NORMAL);
    if (p == NULL) {
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    if (!p->body_done) {
        unlock_state(s);
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("request body not complete"));
    }
    int32_t rc = znx_http_server_reply(service_gen, self->peer_slot, self->peer_generation,
        self->sequence, (uint32_t)status, ctype, (uint32_t)ctype_len, body.buf, (uint32_t)body.len,
        declared ? 3u : 2u, declared_length, a[ARG_keep_alive].u_bool ? 1u : 0u,
        fields, header_count, header_text, header_text_len);
    if (rc != 0) {
        unlock_state(s);
        if (rc == ZNHT_E_REPLY) {
            mp_raise_ValueError(MP_ERROR_TEXT("invalid reply"));
        }
        raise_ffi(rc);
    }
    p->request_replied = true;
    p->request_declared = declared;
    p->declared_left = declared_length;
    p->request_finished = false;
    p->head_sent = false;
#ifdef ZNHT_ANSWER_MS
    p->answer_ms = last_now;
#endif
    step_pending = true;
    unlock_state(s);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_KW(request_reply_obj, 2, request_reply);

static mp_obj_t request_write(mp_obj_t self_in, mp_obj_t data) {
    http_request_t *self = MP_OBJ_TO_PTR(self_in);
    if (!request_owner_ok(self)) {
        mp_raise_OSError(MP_EBADF);
    }
    mp_buffer_info_t buf;
    mp_get_buffer_raise(data, &buf, MP_BUFFER_READ);
    uint32_t s = lock_state();
    ZNHT_TEST_MUTATION(ZNHT_TEST_MUT_WRITE);
    peer_t *p = request_peer_locked(self, REQ_WRITE);
    if (p == NULL) {
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    if (buf.len > p->declared_left) {
        unlock_state(s);
        mp_raise_OSError(MP_EINVAL);
    }
    if (buf.len == 0) {
        unlock_state(s);
        return MP_OBJ_NEW_SMALL_INT(0);
    }
    if (!p->head_sent || p->tx_len >= ZNHT_TX_BUF || p->close_requested || p->request_finished) {
        unlock_state(s);
        return MP_OBJ_NEW_SMALL_INT(0);
    }
    uint32_t room = ZNHT_TX_BUF - p->tx_len;
    znh_zwritten_t written;
    memset(&written, 0, sizeof(written));
    int32_t rc = znx_http_server_write_body(service_gen, self->peer_slot, self->peer_generation,
        self->sequence, last_now, buf.buf, (uint32_t)buf.len, &p->tx[p->tx_len], room, &written);
    if (rc != 0) {
        if (rc == ZNHT_E_STALE) {
            peer_request_abort_locked(p);
        }
        unlock_state(s);
        raise_ffi(rc);
    }
    uint32_t taken = written.taken;
    if (taken > room || taken > p->declared_left) {
        stats.bad_result++;
        peer_request_abort_locked(p);
        unlock_state(s);
        mp_raise_OSError(MP_EIO);
    }
    // Append only: the sent prefix of an in-flight transport send stays at
    // the front and keeps the same epoch. Only abort/reset bumps tx_epoch.
    p->tx_len += taken;
    p->declared_left -= taken;
#ifdef ZNHT_ANSWER_MS
    if (taken > 0) {
        p->answer_ms = last_now;
    }
#endif
    if (written.event.kind == 4) {
        p->finish_after_tx = true;
    }
    if (written.end != 0) {
        p->request_finished = true;
        p->has_request = false;
    }
    step_pending = true;
    unlock_state(s);
    return mp_obj_new_int_from_uint(taken);
}
static MP_DEFINE_CONST_FUN_OBJ_2(request_write_obj, request_write);

static mp_obj_t request_close(mp_obj_t self_in) {
    http_request_t *self = MP_OBJ_TO_PTR(self_in);
    if (!request_owner_ok(self)) {
        mp_raise_OSError(MP_EBADF);
    }
    uint32_t s = lock_state();
    ZNHT_TEST_MUTATION(ZNHT_TEST_MUT_CLOSE);
    peer_t *p = request_peer_locked(self, REQ_CLOSE);
    if (p == NULL) {
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    peer_request_abort_locked(p);
    unlock_state(s);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(request_close_obj, request_close);

// Finaliser: a dropped unreplied request, or a dropped failed streamed reply,
// aborts its peer rather than holding a durable slot until the client closes.
static mp_obj_t request_del(mp_obj_t self_in) {
    http_request_t *self = MP_OBJ_TO_PTR(self_in);
    uint32_t s = lock_state();
    ZNHT_TEST_MUTATION(ZNHT_TEST_MUT_REQUEST_FINALISER);
    peer_t *p = request_peer_locked(self, REQ_CLOSE);
    if (p != NULL) {
        peer_request_abort_locked(p);
    }
    unlock_state(s);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(request_del_obj, request_del);

// ---- module function -----------------------------------------------------

static mp_obj_t znht_http_listen(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum { ARG_port, ARG_clients };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_port, MP_ARG_INT, { .u_int = 8080 } },
        { MP_QSTR_clients, MP_ARG_INT, { .u_int = 4 } },
    };
    mp_arg_val_t a[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args, pos_args, kw_args, MP_ARRAY_SIZE(allowed), allowed, a);
    mp_int_t port = a[ARG_port].u_int;
    mp_int_t clients = a[ARG_clients].u_int;
    if (port < 1 || port > 65535) {
        mp_raise_ValueError(MP_ERROR_TEXT("port 1..65535"));
    }
    if (clients < 1 || clients > 4) {
        mp_raise_ValueError(MP_ERROR_TEXT("clients 1..4"));
    }
    uint8_t slot;
    uint32_t generation;
    if (!current_instance(&slot, &generation)) {
        mp_raise_ValueError(MP_ERROR_TEXT("system code must name an owner"));
    }
    http_server_t *self = mp_obj_malloc_with_finaliser(http_server_t, &znht_server_type);
    memset(&self->service, 0, sizeof(*self) - offsetof(http_server_t, service));
    self->slot = slot;
    self->owner_generation = generation;
    self->port = (uint16_t)port;
    self->clients = (uint8_t)clients;
    self->open = false;

    uint8_t index = ZNHT_MAX_SERVERS;
    uint32_t server_gen = 0;
    const znht_transport_t *svc;
    void *ctx;
    uint32_t s = lock_state();
    svc = transport;
    ctx = transport_ctx;
    if (svc == NULL) {
        unlock_state(s);
        mp_raise_OSError(MP_ENODEV);
    }
    if (service_gen == 0) {
        service_gen = znx_http_server_reset();
    }
    for (uint8_t i = 0; i < ZNHT_MAX_SERVERS; ++i) {
        if (!servers[i].used) {
            index = i;
            break;
        }
    }
    if (index == ZNHT_MAX_SERVERS) {
        unlock_state(s);
        mp_raise_OSError(MP_ENOMEM);
    }
    next_server_gen = next_server_gen + 1u == 0 ? 1u : next_server_gen + 1u;
    server_gen = next_server_gen;
    self->service = service_gen;
    self->server_slot = index;
    self->generation = server_gen;
    servers[index].used = true;
    servers[index].generation = server_gen;
    servers[index].close_pending = false;
    servers[index].listener_open = false;
    servers[index].listener = 0;
    servers[index].obj = self;
    // Temporarily root the wrapper across listen_open(); it is unrooted on
    // return unless a queued event still needs it.
    MP_STATE_VM(znht_roots)[index] = MP_OBJ_FROM_PTR(self);
    unlock_state(s);

    uint32_t listener = 0;
    int32_t rc = svc->listen_open(ctx, slot, generation, (uint16_t)port, &listener);
    if (rc != 0) {
        s = lock_state();
        if (index < ZNHT_MAX_SERVERS && servers[index].used && servers[index].obj == self &&
            servers[index].generation == server_gen) {
            release_server_entry_locked(index);
        }
        unlock_state(s);
        if (rc == ZNHT_T_BUSY) {
            mp_raise_OSError(MP_EADDRINUSE);
        }
        if (rc == ZNHT_T_NOMEM) {
            mp_raise_OSError(MP_ENOMEM);
        }
        mp_raise_OSError(MP_EIO);
    }

    s = lock_state();
    bool still_ours = index < ZNHT_MAX_SERVERS && servers[index].used && servers[index].obj == self &&
        servers[index].generation == server_gen;
    if (!still_ours) {
        if (!queue_listener_close_locked(svc, ctx, listener)) {
            bool retained = retain_orphan_listener_locked(svc, ctx, listener);
            if (retained) {
                step_pending = true;
            } else {
                stats.bad_result++;
            }
        }
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    servers[index].listener = listener;
    servers[index].listener_open = true;
    self->open = true;
    stats.servers_open++;
    step_pending = true;
    server_root_refresh_locked(index);
    unlock_state(s);
    return MP_OBJ_FROM_PTR(self);
}
MP_DEFINE_CONST_FUN_OBJ_KW(znht_http_listen_obj, 0, znht_http_listen);

// ---- event delivery ------------------------------------------------------

static mp_obj_t make_request_obj(const http_event_t *ev) {
    http_request_t *req = mp_obj_malloc_with_finaliser(http_request_t, &znht_request_type);
    memset(&req->service, 0, sizeof(*req) - offsetof(http_request_t, service));
    req->service = ev->service;
    req->server_generation = ev->server_generation;
    req->owner_generation = ev->owner_generation;
    req->peer_generation = ev->peer_generation;
    req->sequence = ev->request_sequence;
    req->server_slot = ev->server_slot;
    req->slot = ev->owner_slot;
    req->peer_slot = ev->peer_slot;
    req->open = true;
    return MP_OBJ_FROM_PTR(req);
}

static const qstr znht_event_fields[4] = {
    MP_QSTR_source, MP_QSTR_kind, MP_QSTR_value, MP_QSTR_error,
};

static mp_obj_t make_record(mp_obj_t source, mp_int_t kind, mp_obj_t value) {
    mp_obj_t items[4] = { source, MP_OBJ_NEW_SMALL_INT(kind), value, MP_OBJ_NEW_SMALL_INT(0) };
    return mp_obj_new_attrtuple(znht_event_fields, 4, items);
}

// Pops the next deliverable event under the lock; invalid or stale events are
// discarded. `release_closed` is set when a CLOSED event should release its
// server entry after the record has been built.
static bool pop_deliverable_locked(uint8_t slot, uint32_t generation, http_event_t *ev,
    mp_obj_t *source_out, bool *release_closed, uint8_t *release_slot) {
    *release_closed = false;
    *release_slot = 0;
    while (queue_pop_locked(slot, ev)) {
        if (ev->owner_slot != slot || ev->owner_generation != generation ||
            ev->server_slot >= ZNHT_MAX_SERVERS) {
            if (ev->server_slot < ZNHT_MAX_SERVERS) {
                server_root_refresh_locked(ev->server_slot);
            }
            continue;
        }
        server_entry_t *entry = &servers[ev->server_slot];
        if (!entry->used || entry->generation != ev->server_generation || entry->obj == NULL) {
            server_root_refresh_locked(ev->server_slot);
            continue;
        }
        if (ev->kind == ZNHT_EVENT_REQUEST) {
            peer_t *p = peer_by_token_locked(ev->peer_slot, ev->peer_generation);
            if (p == NULL || p->close_requested || !entry->obj->open || !p->has_request ||
                p->request_sequence != ev->request_sequence) {
                server_root_refresh_locked(ev->server_slot);
                continue;
            }
        } else if (ev->kind != ZNHT_EVENT_CLOSED) {
            server_root_refresh_locked(ev->server_slot);
            continue;
        }
        queues[slot].reserved++;
        *source_out = MP_OBJ_FROM_PTR(entry->obj);
        if (ev->kind == ZNHT_EVENT_CLOSED && entry->close_pending) {
            *release_closed = true;
            *release_slot = ev->server_slot;
        }
        return true;
    }
    return false;
}

#ifdef ZNHT_TEST
static uint32_t test_append_fail_at = 0xffffffffu;
static uint32_t test_fill_on_raise = 0;
uint32_t znht_test_fill_events(uint8_t slot, uint32_t generation, uint32_t count);
void znht_test_fail_append_after(uint32_t count) {
    test_append_fail_at = count;
}
void znht_test_fill_on_raise(uint32_t count) {
    test_fill_on_raise = count;
}
#endif

typedef struct {
    http_event_t ev;
    bool release_closed;
    uint8_t release_slot;
    mp_obj_t req;
} appended_event_t;

static appended_event_t ht_done[ZO_SLOTS][ZNHT_EVENTS_MAX];
static uint32_t ht_done_n[ZO_SLOTS];
static bool ht_staged[ZO_SLOTS];

// Pops HTTP events and appends their records to `list`, holding reservations
// and closed server entries until commit. A raise requeues every event popped
// in this call (and frees a popped CLOSED reservation) before propagating.
void znht_append_events_stage(uint8_t slot, uint32_t generation, mp_obj_t list, uint32_t max) {
    if (slot >= ZO_SLOTS) {
        return;
    }
    ht_staged[slot] = false;
    ht_done_n[slot] = 0;
    appended_event_t *done = ht_done[slot];
    uint32_t done_n = 0;
    while (done_n < max && done_n < ZNHT_EVENTS_MAX) {
        http_event_t ev;
        mp_obj_t source = MP_OBJ_NULL;
        bool release_closed = false;
        uint8_t release_slot = 0;
        uint32_t s = lock_state();
        bool have = pop_deliverable_locked(slot, generation, &ev, &source, &release_closed, &release_slot);
        unlock_state(s);
        if (!have) {
            break;
        }
        mp_obj_t req_obj = MP_OBJ_NULL;
        nlr_buf_t nlr;
        if (nlr_push(&nlr) == 0) {
#ifdef ZNHT_TEST
            if (done_n == test_append_fail_at) {
                test_append_fail_at = 0xffffffffu;
                if (test_fill_on_raise != 0) {
                    uint32_t fill = test_fill_on_raise;
                    test_fill_on_raise = 0;
                    (void)znht_test_fill_events(slot, generation, fill);
                }
                mp_raise_type(&mp_type_MemoryError);
            }
#endif
            if (ev.kind == ZNHT_EVENT_REQUEST) {
                req_obj = make_request_obj(&ev);
                mp_obj_list_append(list, make_record(source, ZNHT_EVENT_REQUEST, req_obj));
            } else {
                mp_obj_list_append(list, make_record(source, ZNHT_EVENT_CLOSED, mp_const_none));
            }
            nlr_pop();
        } else {
            // Building a record raised after the pop. Requeue the popped
            // event (a REQUEST at the head, or release a popped CLOSED entry),
            // then requeue every event already appended in this call so none
            // is lost. Discarded Request objects are made stale so their
            // finalisers cannot abort a peer whose event is requeued.
            s = lock_state();
            if (req_obj != MP_OBJ_NULL) {
                ((http_request_t *)MP_OBJ_TO_PTR(req_obj))->open = false;
            }
            for (uint32_t i = done_n; i > 0; --i) {
                if (done[i - 1].req != MP_OBJ_NULL) {
                    ((http_request_t *)MP_OBJ_TO_PTR(done[i - 1].req))->open = false;
                }
            }
            if (ev.kind == ZNHT_EVENT_REQUEST) {
                if (!queue_requeue_front_locked(slot, &ev)) {
                    stats.bad_result++;
                }
            } else {
                // Not requeued: free the reservation held by the popped event.
                queue_release_reserved_locked(slot);
                if (ev.kind == ZNHT_EVENT_CLOSED && release_closed &&
                    release_slot < ZNHT_MAX_SERVERS && servers[release_slot].used &&
                    servers[release_slot].generation == ev.server_generation) {
                    release_server_entry_locked(release_slot);
                }
            }
            for (uint32_t i = done_n; i > 0; --i) {
                if (!queue_requeue_front_locked(slot, &done[i - 1].ev)) {
                    stats.bad_result++;
                }
            }
            if (ev.kind == ZNHT_EVENT_REQUEST && ev.server_slot < ZNHT_MAX_SERVERS) {
                server_root_refresh_locked(ev.server_slot);
            }
            for (uint32_t i = done_n; i > 0; --i) {
                if (done[i - 1].ev.server_slot < ZNHT_MAX_SERVERS) {
                    server_root_refresh_locked(done[i - 1].ev.server_slot);
                }
            }
            ht_staged[slot] = false;
            ht_done_n[slot] = 0;
            unlock_state(s);
            signal_owner(slot, generation);
            nlr_jump(nlr.ret_val);
        }
        done[done_n].ev = ev;
        done[done_n].release_closed = release_closed;
        done[done_n].release_slot = release_slot;
        done[done_n].req = req_obj;
        done_n++;
    }
    uint32_t s = lock_state();
    ht_done_n[slot] = done_n;
    ht_staged[slot] = true;
    unlock_state(s);
}

void znht_append_events_commit(uint8_t slot, uint32_t generation) {
    if (slot >= ZO_SLOTS || !ht_staged[slot]) {
        return;
    }
    appended_event_t *done = ht_done[slot];
    uint32_t done_n = ht_done_n[slot];
    uint32_t s = lock_state();
    for (uint32_t i = 0; i < done_n; ++i) {
        queue_release_reserved_locked(slot);
        http_event_t *ev = &done[i].ev;
        if (ev->kind == ZNHT_EVENT_CLOSED && done[i].release_closed) {
            if (done[i].release_slot < ZNHT_MAX_SERVERS &&
                servers[done[i].release_slot].used &&
                servers[done[i].release_slot].generation == ev->server_generation &&
                servers[done[i].release_slot].close_pending) {
                release_server_entry_locked(done[i].release_slot);
            }
        } else if (ev->server_slot < ZNHT_MAX_SERVERS) {
            server_root_refresh_locked(ev->server_slot);
        }
    }
    bool pending = queue_has_locked(slot);
    ht_staged[slot] = false;
    ht_done_n[slot] = 0;
    unlock_state(s);
    if (pending) {
        signal_owner(slot, generation);
    }
}

void znht_append_events_rollback(uint8_t slot, uint32_t generation) {
    if (slot >= ZO_SLOTS || !ht_staged[slot]) {
        return;
    }
    appended_event_t *done = ht_done[slot];
    uint32_t done_n = ht_done_n[slot];
    uint32_t s = lock_state();
    for (uint32_t i = done_n; i > 0; --i) {
        if (done[i - 1].req != MP_OBJ_NULL) {
            ((http_request_t *)MP_OBJ_TO_PTR(done[i - 1].req))->open = false;
        }
    }
    for (uint32_t i = done_n; i > 0; --i) {
        if (!queue_requeue_front_locked(slot, &done[i - 1].ev)) {
            stats.bad_result++;
        }
    }
    for (uint32_t i = 0; i < done_n; ++i) {
        if (done[i].ev.server_slot < ZNHT_MAX_SERVERS) {
            server_root_refresh_locked(done[i].ev.server_slot);
        }
    }
    ht_staged[slot] = false;
    ht_done_n[slot] = 0;
    unlock_state(s);
    signal_owner(slot, generation);
}

mp_obj_t znht_append_events(uint8_t slot, uint32_t generation, mp_obj_t list, uint32_t max) {
    znht_append_events_stage(slot, generation, list, max);
    znht_append_events_commit(slot, generation);
    return list;
}

// ---- transport stepping --------------------------------------------------

#ifdef ZNET_WITH_PORTAL
// Runs the portal decision for one parsed request while the port lock is
// held. Returns the fixed Location length to redirect to, or 0 to pass the
// request to the app. A body-bearing request arrives as kind 1 (Head), so
// this must run before either kind delivers a REQUEST.
static int32_t portal_location_locked(peer_t *p, uint32_t sequence, uint8_t *out, uint32_t cap) {
    uint8_t np_method[8];
    uint8_t np_path[260];
    uint8_t np_host[260];
    int32_t mlen = znx_http_server_method(service_gen, p->peer_slot,
        p->peer_generation, sequence, np_method, (uint32_t)sizeof(np_method));
    int32_t plen = znx_http_server_path(service_gen, p->peer_slot,
        p->peer_generation, sequence, np_path, (uint32_t)sizeof(np_path));
    int32_t hlen = znx_http_server_header(service_gen, p->peer_slot,
        p->peer_generation, sequence, (const uint8_t *)"Host", 4, np_host,
        (uint32_t)sizeof(np_host));
    if (mlen < 0) {
        mlen = 0;
    }
    if (plen < 0) {
        plen = 0;
    }
    if (hlen < 0) {
        hlen = 0;
    }
    int32_t redir = znpt_request_hook((uint8_t)p->server_slot, p->server_generation,
        np_method, (uint32_t)mlen, np_path, (uint32_t)plen, np_host, (uint32_t)hlen,
        out, cap);
    return redir > 0 ? redir : 0;
}

// Queues the fixed local 302 and closes the peer after it drains. Returns
// false if the session refused the reply, in which case the caller must
// abort the peer rather than deliver the request to the app.
static bool portal_reply_redirect_locked(peer_t *p, uint32_t sequence, const uint8_t *loc,
                                         uint32_t loc_len) {
    int32_t rrc = znx_http_server_reply_location(service_gen, p->peer_slot,
        p->peer_generation, sequence, 302, loc, loc_len, NULL, 0, NULL, 0, 0);
    if (rrc != 0) {
        stats.bad_result++;
        return false;
    }
    p->portal_redirect = false;
    p->request_replied = true;
    p->request_declared = false;
    p->declared_left = 0;
    p->request_finished = false;
    step_pending = true;
    return true;
}
#endif

static void handle_event_locked(peer_t *p, const znh_zevent_t *ev, ops_t *ops, wake_t *wake) {
    switch (ev->kind) {
        case 1: { // Head: a body follows; deliver the request now and stream the body.
            p->event_seq = ev->sequence;
            p->request_sequence = ev->sequence;
            p->has_request = true;
            p->request_replied = false;
            p->request_declared = false;
            p->request_finished = false;
            p->declared_left = 0;
            p->body_len = 0;
            p->body_read = 0;
            p->body_done = false;
            p->read_waiting = false;
            p->head_sent = false;
#ifdef ZNET_WITH_PORTAL
            p->portal_redirect = false;
            p->portal_loc_len = 0;
            uint8_t np_loc[300];
            int32_t redir = portal_location_locked(p, ev->sequence, np_loc, (uint32_t)sizeof(np_loc));
            if (redir > 0) {
                // The body still follows and the session only accepts a
                // reply once it is complete. Keep the fixed Location, discard
                // body bytes as they arrive, and answer 302 at kind 2 without
                // ever queueing a REQUEST event for the app.
                p->portal_redirect = true;
                p->portal_loc_len = (uint16_t)redir;
                memcpy(p->portal_loc, np_loc, (size_t)redir);
                stats.requests++;
                break;
            }
#endif
            stats.requests++;
            http_event_t out;
            memset(&out, 0, sizeof(out));
            out.kind = ZNHT_EVENT_REQUEST;
            out.owner_slot = p->owner_slot;
            out.owner_generation = p->owner_generation;
            out.server_slot = (uint8_t)p->server_slot;
            out.server_generation = p->server_generation;
            out.service = p->service;
            out.peer_slot = p->peer_slot;
            out.peer_generation = p->peer_generation;
            out.request_sequence = ev->sequence;
            if (!queue_push_locked(&out)) {
                peer_request_abort_locked(p);
            } else {
                server_root_refresh_locked(out.server_slot);
                wake_add(wake, p->owner_slot, p->owner_generation);
            }
            break;
        }
        case 2: { // Request complete: after Head, or a bodyless request.
#ifdef ZNHT_ANSWER_MS
            p->answer_ms = last_now;
#endif
            if (ev->sequence == p->event_seq && p->has_request) {
                p->body_done = true;
#ifdef ZNET_WITH_PORTAL
                if (p->portal_redirect) {
                    if (!portal_reply_redirect_locked(p, ev->sequence, p->portal_loc,
                                                      p->portal_loc_len)) {
                        peer_request_abort_locked(p);
                    }
                    break;
                }
#endif
                if (p->read_waiting) {
                    p->read_waiting = false;
                    wake_add(wake, p->owner_slot, p->owner_generation);
                }
            } else {
                p->event_seq = ev->sequence;
                p->request_sequence = ev->sequence;
                p->has_request = true;
                p->request_replied = false;
                p->request_declared = false;
                p->request_finished = false;
                p->declared_left = 0;
                p->body_len = 0;
                p->body_read = 0;
                p->body_done = true;
                p->read_waiting = false;
                p->head_sent = false;
#ifdef ZNET_WITH_PORTAL
                p->portal_redirect = false;
                p->portal_loc_len = 0;
                uint8_t np_loc[300];
                int32_t redir = portal_location_locked(p, ev->sequence, np_loc,
                                                       (uint32_t)sizeof(np_loc));
                if (redir > 0) {
                    stats.requests++;
                    if (!portal_reply_redirect_locked(p, ev->sequence, np_loc, (uint32_t)redir)) {
                        peer_request_abort_locked(p);
                    }
                    break;
                }
#endif
                stats.requests++;
                http_event_t out;
                memset(&out, 0, sizeof(out));
                out.kind = ZNHT_EVENT_REQUEST;
                out.owner_slot = p->owner_slot;
                out.owner_generation = p->owner_generation;
                out.server_slot = (uint8_t)p->server_slot;
                out.server_generation = p->server_generation;
                out.service = p->service;
                out.peer_slot = p->peer_slot;
                out.peer_generation = p->peer_generation;
                out.request_sequence = ev->sequence;
                if (!queue_push_locked(&out)) {
                    peer_request_abort_locked(p);
                } else {
                    server_root_refresh_locked(out.server_slot);
                    wake_add(wake, p->owner_slot, p->owner_generation);
                }
            }
            break;
        }
        case 3: // Rejected: the session queues the error reply and closes after it.
            stats.rejected++;
            p->has_request = false;
            p->read_waiting = false;
            break;
        case 4: // Close: the session says close the transport.
            peer_request_abort_locked(p);
            break;
        default:
            break;
    }
}

static int32_t server_count_durable_locked(uint8_t server_slot, uint32_t server_gen) {
    int32_t n = 0;
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        peer_t *p = &peers[i];
        if (p->used && p->server_slot == (int8_t)server_slot && p->server_generation == server_gen &&
            p->durable) {
            n++;
        }
    }
    return n;
}

// True when a new connection of this server would get a session: a durable one
// within the server's limit, or the transient one that all servers share.
static bool server_room_locked(uint8_t server_index, const http_server_t *srv) {
    int32_t durable = znx_http_server_count(service_gen, 1);
    if (durable >= 0 && durable < (int32_t)ZNHT_MAX_DURABLE &&
        server_count_durable_locked(server_index, srv->generation) < (int32_t)srv->clients) {
        return true;
    }
    return znx_http_server_count(service_gen, 2) == 0;
}

// Takes one queued connection of the server, if a session is free for it. A
// connection that has no session stays in the listener's queue: the next step
// asks again, so it needs no new event.
static bool accept_one(uint8_t server_index, uint32_t now) {
    uint32_t s = lock_state();
    server_entry_t *entry = &servers[server_index];
    if (!entry->used || entry->obj == NULL || !entry->obj->open || !entry->listener_open ||
        transport == NULL) {
        unlock_state(s);
        return false;
    }
    http_server_t *srv = entry->obj;
    if (!server_room_locked(server_index, srv)) {
        unlock_state(s);
        return false;
    }
    uint32_t server_gen = srv->generation;
    uint32_t listener = entry->listener;
    const znht_transport_t *tr = transport;
    void *ctx = transport_ctx;
    listener_inflight = true;
    listener_inflight_token = listener;
    unlock_state(s);

    uint32_t conn = 0;
    int32_t rc = tr->accept(ctx, listener, &conn);
    s = lock_state();
    listener_inflight = false;
    if (rc != 0) {
        if (rc < 0) {
            stats.bad_result++;
        }
        unlock_state(s);
        return false;
    }
    if (conn == 0) {
        stats.bad_result++;
        unlock_state(s);
        return false;
    }

    entry = &servers[server_index];
    if (!entry->used || entry->obj == NULL || !entry->obj->open || !entry->listener_open ||
        entry->generation != server_gen || transport == NULL) {
        stats.refused++;
        stats.transport_closes++;
        unlock_state(s);
        tr->close(ctx, conn);
        return true;
    }
    srv = entry->obj;
    uint32_t class = 0;
    uint32_t ps = 0;
    uint32_t pg = 0;
    int32_t opened = 1;
    if (server_count_durable_locked(server_index, srv->generation) < (int32_t)srv->clients) {
        opened = znx_http_server_open(service_gen, 1, now, &ps, &pg);
        if (opened == 0) {
            class = 1;
        }
    }
    if (class == 0) {
        opened = znx_http_server_open(service_gen, 2, now, &ps, &pg);
        if (opened == 0) {
            class = 2;
        }
    }
    if (class == 0) {
        if (opened != ZNHT_E_FULL) {
            stats.bad_result++;
        }
        stats.transport_closes++;
        stats.refused++;
        unlock_state(s);
        tr->close(ctx, conn);
        return true;
    }
    if (ps >= ZNHT_MAX_PEERS || peers[ps].used) {
        stats.bad_result++;
        (void)znx_http_server_closed(service_gen, ps, pg);
        stats.transport_closes++;
        stats.refused++;
        unlock_state(s);
        tr->close(ctx, conn);
        return true;
    }
    peer_t *p = &peers[ps];
    memset(p, 0, sizeof(*p));
    p->used = true;
    p->server_slot = (int8_t)server_index;
    p->server_generation = srv->generation;
    p->owner_slot = srv->slot;
    p->owner_generation = srv->owner_generation;
    p->service = service_gen;
    p->conn = conn;
    p->peer_slot = (uint8_t)ps;
    p->peer_generation = pg;
    p->durable = class == 1;
    stats.accepted++;
    stats.peers_open++;
    unlock_state(s);
    return true;
}

#ifdef ZNET_WITH_WS
// One fair turn of a WebSocket peer on core 0. The HTTP peer slot, its conn and
// the transport stay owned by this file; znet_ws.c holds the protocol state
// through the ws.rs FFI. Transport calls drop the port lock as in N68.
static void ws_peer_turn(uint8_t pslot, uint32_t pgen, uint32_t now) {
    uint32_t s = lock_state();
    peer_t *p = peer_by_token_locked(pslot, pgen);
    if (p == NULL || p->close_requested || !p->ws || p->tx_len != 0) {
        unlock_state(s);
        return;
    }
    uint32_t service = p->service;
    int32_t chk = znws_check_locked(service, pslot, pgen, now);
    if (chk != 0) {
        peer_request_abort_locked(p);
        unlock_state(s);
        return;
    }
    uint8_t buf[ZNHT_READ_STEP];
    uint32_t len = 0;
    int32_t rc = znws_take_chunk_locked(service, pslot, pgen, buf, (uint32_t)sizeof(buf), &len);
    if (rc < 0) {
        peer_request_abort_locked(p);
        unlock_state(s);
        return;
    }
    if (len > 0) {
        if (p->io_inflight) {
            unlock_state(s);
            return;
        }
        const znht_transport_t *tr = transport;
        void *ctx = transport_ctx;
        uint32_t conn = p->conn;
        uint32_t epoch = p->tx_epoch;
        if (tr == NULL) {
            peer_request_abort_locked(p);
            unlock_state(s);
            return;
        }
        p->io_inflight = true;
        p->tx_inflight = true;
        unlock_state(s);
        int32_t n = tr->send(ctx, conn, buf, len);
        s = lock_state();
        p = peer_by_token_locked(pslot, pgen);
        if (p == NULL) {
            unlock_state(s);
            return;
        }
        p->io_inflight = false;
        p->tx_inflight = false;
        if (p->close_requested) {
            unlock_state(s);
            return;
        }
        if (n == ZNHT_T_WOULD_BLOCK || n == 0) {
            znws_note_blocked_locked(service, pslot, pgen, now);
            unlock_state(s);
            return;
        }
        if (n < 0 || (uint32_t)n > len) {
            stats.bad_result++;
            peer_request_abort_locked(p);
            unlock_state(s);
            return;
        }
        if (p->tx_epoch != epoch) {
            unlock_state(s);
            return;
        }
        int32_t ar = znws_send_result_locked(service, pslot, pgen, (uint32_t)n, now);
        if (ar < 0) {
            peer_request_abort_locked(p);
            unlock_state(s);
            return;
        }
    }
    if (p->in_len == 0 && !p->eof_pending && !p->eof_sent) {
        const znht_transport_t *tr = transport;
        void *ctx = transport_ctx;
        uint32_t conn = p->conn;
        if (tr == NULL) {
            peer_request_abort_locked(p);
            unlock_state(s);
            return;
        }
        uint8_t tmp[ZNHT_READ_STEP];
        p->io_inflight = true;
        unlock_state(s);
        int32_t got = tr->recv(ctx, conn, tmp, ZNHT_READ_STEP);
        s = lock_state();
        p = peer_by_token_locked(pslot, pgen);
        if (p == NULL) {
            unlock_state(s);
            return;
        }
        p->io_inflight = false;
        if (p->close_requested) {
            unlock_state(s);
            return;
        }
        if (got > (int32_t)ZNHT_READ_STEP) {
            stats.bad_result++;
            peer_request_abort_locked(p);
            unlock_state(s);
            return;
        }
        if (got > 0) {
            memcpy(p->in, tmp, (size_t)got);
            p->in_len = (uint32_t)got;
        } else if (got == 0) {
            p->eof_pending = true;
        } else if (got != ZNHT_T_WOULD_BLOCK) {
            peer_request_abort_locked(p);
            unlock_state(s);
            return;
        }
    }
    for (int guard = 0; guard < 4 && p->used && !p->close_requested && p->in_len > 0; ++guard) {
        uint32_t consumed = 0;
        int32_t rr = znws_read_locked(service, pslot, pgen, now, p->in, p->in_len, &consumed);
        if (rr < 0) {
            peer_request_abort_locked(p);
            break;
        }
        if (consumed > p->in_len) {
            stats.bad_result++;
            peer_request_abort_locked(p);
            break;
        }
        if (consumed > 0) {
            uint32_t left = p->in_len - consumed;
            if (left > 0) {
                memmove(p->in, p->in + consumed, left);
            }
            p->in_len = left;
        }
        if (consumed == 0) {
            break;
        }
    }
    if (!p->used || p->close_requested) {
        unlock_state(s);
        return;
    }
    if (p->in_len == 0 && p->eof_pending && !p->eof_sent) {
        p->eof_sent = true;
        peer_request_abort_locked(p);
        unlock_state(s);
        return;
    }
    chk = znws_check_locked(service, pslot, pgen, now);
    if (chk != 0) {
        peer_request_abort_locked(p);
    }
    unlock_state(s);
}

// Runs the WS deadline check while the 101 response is still in p->tx, and
// records a blocked flush as a stalled send (or clears the stall clock when
// some bytes moved). Without this, a peer that stops reading before the 101
// drains would never hit ZNWS_STALL_MS or its close deadline.
static void ws_peer_flush_turn(uint8_t pslot, uint32_t pgen, uint32_t now, uint32_t service,
    uint32_t before, bool blocked) {
    uint32_t s = lock_state();
    peer_t *p = peer_by_token_locked(pslot, pgen);
    if (p == NULL || !p->used || p->close_requested || !p->ws) {
        unlock_state(s);
        return;
    }
    if (p->tx_len < before) {
        znws_note_progress_locked(service, pslot, pgen);
    } else if (blocked) {
        znws_note_blocked_locked(service, pslot, pgen, now);
    }
    int32_t deadline = znws_check_locked(service, pslot, pgen, now);
    if (deadline != 0) {
        peer_request_abort_locked(p);
    }
    unlock_state(s);
}
#endif

static void process_peer(uint8_t pslot, uint32_t pgen, uint32_t now) {
    wake_t wake;
    memset(&wake, 0, sizeof(wake));
    bool try_flush = false;

    uint32_t s = lock_state();
    peer_t *p = peer_by_token_locked(pslot, pgen);
    if (p == NULL || p->close_requested) {
        unlock_state(s);
        return;
    }
    if (p->tx_len > 0) {
        bool ws_pending = false;
        uint32_t service = 0;
        uint32_t before = p->tx_len;
#ifdef ZNET_WITH_WS
        ws_pending = p->ws;
        service = p->service;
#endif
        unlock_state(s);
        bool blocked = false;
        tx_result_t tr = peer_tx_flush(pslot, pgen, &blocked);
        if (tr != TX_EMPTY) {
#ifdef ZNET_WITH_WS
            if (ws_pending) {
                ws_peer_flush_turn(pslot, pgen, now, service, before, blocked);
            }
#else
            (void)ws_pending;
            (void)service;
            (void)before;
            (void)blocked;
#endif
            return;
        }
        s = lock_state();
        p = peer_by_token_locked(pslot, pgen);
        if (p == NULL || p->close_requested) {
            unlock_state(s);
            return;
        }
#ifdef ZNET_WITH_WS
        if (p->ws) {
            // The 101 drained: bytes were accepted, so clear the stall clock.
            znws_note_progress_locked(service, pslot, pgen);
        }
#endif
    }
    if (p->finish_after_tx && p->tx_len == 0) {
        peer_request_abort_locked(p);
        unlock_state(s);
        return;
    }
#ifdef ZNET_WITH_WS
    if (p->ws) {
        unlock_state(s);
        ws_peer_turn(pslot, pgen, now);
        return;
    }
#endif
    int32_t state = znx_http_server_state(service_gen, pslot, pgen);
    if (state < 0) {
        if (state != ZNHT_E_STALE) {
            stats.bad_result++;
        }
        peer_request_abort_locked(p);
        unlock_state(s);
        return;
    }
    if (state == 5) {
        peer_request_abort_locked(p);
        unlock_state(s);
        return;
    }

    if (state == 0 || state == 1 || state == 4) {
        if (p->in_len == 0 && !p->eof_pending && !p->eof_sent) {
            const znht_transport_t *tr = transport;
            void *ctx = transport_ctx;
            uint32_t conn = p->conn;
            if (tr == NULL) {
                peer_request_abort_locked(p);
                unlock_state(s);
                return;
            }
            uint8_t tmp[ZNHT_READ_STEP];
            p->io_inflight = true;
            unlock_state(s);
            int32_t got = tr->recv(ctx, conn, tmp, ZNHT_READ_STEP);
            s = lock_state();
            p = peer_by_token_locked(pslot, pgen);
            if (p == NULL) {
                unlock_state(s);
                return;
            }
            p->io_inflight = false;
            if (p->close_requested) {
                unlock_state(s);
                return;
            }
            if (got > (int32_t)ZNHT_READ_STEP) {
                stats.bad_result++;
                peer_request_abort_locked(p);
                unlock_state(s);
                return;
            }
            if (got > 0) {
                memcpy(p->in, tmp, (size_t)got);
                p->in_len = (uint32_t)got;
            } else if (got == 0) {
                p->eof_pending = true;
            } else if (got != ZNHT_T_WOULD_BLOCK) {
                peer_request_abort_locked(p);
                unlock_state(s);
                return;
            }
        }

        for (int guard = 0; guard < 4 && p->used && !p->close_requested; ++guard) {
            state = znx_http_server_state(service_gen, pslot, pgen);
            if (state < 0) {
                if (state != ZNHT_E_STALE) {
                    stats.bad_result++;
                }
                peer_request_abort_locked(p);
                break;
            }
            if (!(state == 0 || state == 1 || state == 4)) {
                break;
            }
            if (p->body_read > 0) {
                if (p->body_read >= p->body_len) {
                    p->body_read = 0;
                    p->body_len = 0;
                } else {
                    memmove(p->body, p->body + p->body_read, p->body_len - p->body_read);
                    p->body_len -= p->body_read;
                    p->body_read = 0;
                }
            }
            uint32_t room = ZNHT_BODY_BUF - p->body_len;
            if (state != 1 && p->in_len == 0) {
                break;
            }
            if (state == 1 && room == 0) {
                break;
            }
            uint8_t *body_out = room > 0 ? &p->body[p->body_len] : NULL;
            znh_zreceived_t got;
            memset(&got, 0, sizeof(got));
            int32_t rc = znx_http_server_receive(service_gen, p->peer_slot, p->peer_generation, now,
                p->in, p->in_len, body_out, room, &got);
            if (rc != 0) {
                if (rc != ZNHT_E_STALE) {
                    stats.bad_result++;
                }
                peer_request_abort_locked(p);
                break;
            }
            if (got.consumed > p->in_len || got.body_written > room) {
                stats.bad_result++;
                peer_request_abort_locked(p);
                break;
            }
            if (got.consumed > 0) {
                uint32_t left = p->in_len - got.consumed;
                if (left > 0) {
                    memmove(p->in, p->in + got.consumed, left);
                }
                p->in_len = left;
            }
            p->body_len += got.body_written;
#ifdef ZNET_WITH_PORTAL
            if (p->portal_redirect) {
                // The request is already answered with a redirect at body
                // completion; discard the streamed body so the run stays
                // bounded and the parser can finish it.
                p->body_len = 0;
                p->body_read = 0;
            }
#endif
            if (got.body_written > 0 && p->read_waiting) {
                p->read_waiting = false;
                wake_add(&wake, p->owner_slot, p->owner_generation);
            }
            if (got.event.kind != 0) {
                handle_event_locked(p, &got.event, NULL, &wake);
                if (!p->used || p->close_requested) {
                    break;
                }
            }
            bool progress = got.consumed > 0 || got.body_written > 0 || got.event.kind != 0;
            if (!progress) {
                break;
            }
        }
        if (!p->used || p->close_requested) {
            goto done_locked;
        }
        if (p->in_len == 0 && p->eof_pending && !p->eof_sent) {
            znh_zevent_t ev;
            memset(&ev, 0, sizeof(ev));
            int32_t rc = znx_http_server_eof(service_gen, p->peer_slot, p->peer_generation, &ev);
            if (rc == 0) {
                p->eof_sent = true;
                if (ev.kind != 0) {
                    handle_event_locked(p, &ev, NULL, &wake);
                }
            } else if (rc == ZNHT_E_STALE) {
                peer_request_abort_locked(p);
            } else {
                stats.bad_result++;
                peer_request_abort_locked(p);
            }
            if (!p->used || p->close_requested) {
                goto done_locked;
            }
        }
    }

    // Drain a queued reply through the bounded N67 send step.
    if (p->tx_len == 0 && !p->finish_after_tx && !p->close_requested) {
        state = znx_http_server_state(service_gen, p->peer_slot, p->peer_generation);
        if (state == 3) {
            znh_zsent_t sent;
            memset(&sent, 0, sizeof(sent));
            int32_t rc = znx_http_server_send(service_gen, p->peer_slot, p->peer_generation, now,
                p->tx, ZNHT_TX_BUF, &sent);
            if (rc != 0) {
                if (rc != ZNHT_E_STALE) {
                    stats.bad_result++;
                }
                peer_request_abort_locked(p);
                goto done_locked;
            }
            if (sent.sent > ZNHT_READ_STEP || sent.sent > ZNHT_TX_BUF) {
                stats.bad_result++;
                peer_request_abort_locked(p);
                goto done_locked;
            }
            if (sent.event.kind == 4) {
                p->finish_after_tx = true;
            }
            if (sent.end != 0) {
                p->request_finished = true;
                p->has_request = false;
            }
            if (sent.sent > 0) {
                p->tx_len = sent.sent;
                p->tx_epoch++;
                try_flush = true;
            } else if (!p->finish_after_tx) {
                p->head_sent = true;
            }
            if (p->tx_len == 0 && p->finish_after_tx) {
                peer_request_abort_locked(p);
            }
        } else if (state == 5) {
            peer_request_abort_locked(p);
        }
    }

done_locked:
    unlock_state(s);
    if (wake.on) {
        signal_owner(wake.slot, wake.generation);
    }
    if (try_flush) {
        (void)peer_tx_flush(pslot, pgen, NULL);
    }
}

// Closes one peer's transport on core 0, after any send/recv for its token has
// returned. The synchronous znht_conn_closed() callback from tr->close()
// finalizes the peer; if the transport does not call it, this routine does.
static void step_drain_peer_closes(void) {
    for (;;) {
        ops_t ops;
        memset(&ops, 0, sizeof(ops));
        uint8_t pslot = 0;
        uint32_t pgen = 0;
        uint32_t conn = 0;
        const znht_transport_t *tr = NULL;
        void *ctx = NULL;
        bool found = false;
        uint32_t s = lock_state();
        for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
            peer_t *candidate = &peers[i];
            if (candidate->used && candidate->close_requested && !candidate->io_inflight) {
                pslot = i;
                pgen = candidate->peer_generation;
                conn = candidate->conn;
                tr = transport;
                ctx = transport_ctx;
                if (!candidate->close_silent && tr != NULL && conn != 0) {
                    stats.transport_closes++;
                }
                candidate->io_inflight = true;
                found = true;
                break;
            }
        }
        unlock_state(s);
        if (!found) {
            break;
        }
        if (tr != NULL && conn != 0) {
            tr->close(ctx, conn);
        }
        s = lock_state();
        peer_t *p = peer_by_token_locked(pslot, pgen);
        if (p != NULL && p->used) {
            p->io_inflight = false;
            peer_finalize_locked(p, &ops);
        }
        unlock_state(s);
        ops_finish(&ops);
    }
}

static void step_drain_listener_closes(void) {
    for (;;) {
        pending_listener_op_t item;
        bool have = false;
        uint32_t s = lock_state();
        // Move a listener whose close could not be queued (full table) from
        // its server entry into the table now that there is room.
        if (pending_listener_count < ZNHT_PENDING_LISTENERS) {
            while (orphan_listener_count > 0 && pending_listener_count < ZNHT_PENDING_LISTENERS) {
                pending_listener_op_t *orphan = &orphan_listeners[0];
                if (!queue_listener_close_locked(orphan->tr, orphan->ctx, orphan->listener)) {
                    break;
                }
                for (uint8_t o = 1; o < orphan_listener_count; ++o) {
                    orphan_listeners[o - 1] = orphan_listeners[o];
                }
                orphan_listener_count--;
            }
            for (uint8_t i = 0; i < ZNHT_MAX_SERVERS; ++i) {
                server_entry_t *entry = &servers[i];
                if (!entry->used || !entry->listener_open) {
                    continue;
                }
                if (entry->obj != NULL && entry->obj->open) {
                    continue;
                }
                if (listener_inflight && entry->listener == listener_inflight_token) {
                    continue;
                }
                if (!queue_listener_close_locked(transport, transport_ctx, entry->listener)) {
                    break;
                }
                entry->listener_open = false;
                entry->listener = 0;
                if (entry->obj == NULL) {
                    release_server_entry_locked(i);
                }
                break;
            }
        }
        if (pending_listener_count > 0) {
            if (listener_inflight && pending_listeners[pending_listener_head].listener ==
                listener_inflight_token) {
                unlock_state(s);
                break;
            }
            item = pending_listeners[pending_listener_head];
            pending_listener_head = (uint8_t)((pending_listener_head + 1u) % ZNHT_PENDING_LISTENERS);
            pending_listener_count--;
            have = true;
        }
        unlock_state(s);
        if (!have) {
            break;
        }
        if (item.tr != NULL) {
            item.tr->listen_close(item.ctx, item.listener);
        }
    }
}

#ifdef ZNHT_ANSWER_MS
// The session has no deadline while it waits for the app. Ends a peer whose
// app owes the reply head, or more bytes of a length reply, for too long.
// Called with the port lock held.
static void expire_unanswered_locked(uint32_t now) {
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        peer_t *p = &peers[i];
        if (!p->used || !p->has_request || !p->body_done) {
            continue; // the session's deadlines cover an unfinished request
        }
        if (p->request_replied && p->declared_left == 0) {
            continue; // the app has given the whole reply; the transport's rules
        }
        if ((uint32_t)(now - p->answer_ms) >= ZNHT_ANSWER_MS) {
            peer_request_abort_locked(p);
        }
    }
}
#endif

void znht_step(uint32_t now) {
#ifdef ZNET_WITH_PORTAL
    znpt_step();
#endif
    uint32_t s = lock_state();
    ZNHT_TEST_MUTATION(ZNHT_TEST_MUT_STEP);
    last_now = now;
    step_pending = false;
    if (transport == NULL || service_gen == 0) {
        unlock_state(s);
        return;
    }
    // Expire first with the step clock.
    znh_zevent_t evs[ZNHT_MAX_PEERS];
    memset(evs, 0, sizeof(evs));
    int32_t n = znx_http_server_expire(service_gen, now, evs, ZNHT_MAX_PEERS);
    if (n < 0) {
        if (n != ZNHT_E_STALE) {
            stats.bad_result++;
        }
    } else {
        for (int32_t i = 0; i < n && i < (int32_t)ZNHT_MAX_PEERS; ++i) {
            if (evs[i].kind == 4) {
                peer_t *p = peer_by_token_locked(evs[i].slot, evs[i].generation);
                if (p != NULL) {
                    peer_request_abort_locked(p);
                }
            }
        }
    }
#ifdef ZNHT_ANSWER_MS
    expire_unanswered_locked(now);
#endif
    unlock_state(s);

    // Deferred closes whose transport call is no longer in flight.
    step_drain_peer_closes();
    step_drain_listener_closes();

    // Accept queued connections while a session is free, one per server and
    // round. A round starts after the server that got the last one, so every
    // server with a queue gets a freed session in turn.
    uint8_t first = accept_cursor;
    bool again = true;
    for (int round = 0; again && round < (int)(ZNHT_MAX_PEERS + 2u); ++round) {
        again = false;
        for (uint8_t k = 0; k < ZNHT_MAX_SERVERS; ++k) {
            uint8_t i = (uint8_t)((first + k) % ZNHT_MAX_SERVERS);
            if (accept_one(i, now)) {
                accept_cursor = (uint8_t)((i + 1u) % ZNHT_MAX_SERVERS);
                again = true;
            }
        }
    }
    step_drain_listener_closes();
    step_drain_peer_closes();

    // One fair turn per active peer, rotating over the N67 slots.
    s = lock_state();
    uint8_t start = peer_cursor;
    unlock_state(s);
    for (uint8_t step = 0; step < ZNHT_MAX_PEERS; ++step) {
        uint8_t index = (uint8_t)((start + step) % ZNHT_MAX_PEERS);
        s = lock_state();
        bool run = peers[index].used && !peers[index].close_requested;
        uint32_t pgen = peers[index].peer_generation;
        unlock_state(s);
        if (run) {
            process_peer(index, pgen, now);
        }
    }
    step_drain_peer_closes();
    step_drain_listener_closes();
    s = lock_state();
    peer_cursor = (uint8_t)((start + ZNHT_MAX_PEERS - 1u) % ZNHT_MAX_PEERS);
    unlock_state(s);
#ifdef ZNET_WITH_WS
    znws_deliver_signals();
#endif
}

// ---- binding lifecycle ---------------------------------------------------

void znht_bind(const znht_transport_t *svc, void *ctx) {
    uint32_t s = lock_state();
    transport = svc;
    transport_ctx = ctx;
    if (svc != NULL && service_gen == 0) {
        service_gen = znx_http_server_reset();
    }
    unlock_state(s);
}

static void close_all_locked(bool silent) {
    if (silent) {
        for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
            if (peers[i].used) {
                peers[i].close_silent = true;
            }
        }
    }
    for (uint8_t i = 0; i < ZNHT_MAX_SERVERS; ++i) {
        if (servers[i].used && servers[i].obj != NULL) {
            server_close_locked(servers[i].obj, false, NULL);
        }
        if (servers[i].used) {
            release_server_entry_locked(i);
        }
    }
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        if (peers[i].used) {
            peer_request_abort_locked(&peers[i]);
        }
    }
}

void znht_shutdown(void) {
    uint32_t s = lock_state();
    close_all_locked(false);
    for (uint8_t i = 0; i < ZO_SLOTS; ++i) {
        queue_clear_locked(i);
    }
#ifdef ZNET_WITH_WS
    znws_clear_all();
#endif
    service_gen = znx_http_server_reset();
    step_pending = true;
    unlock_state(s);
#ifdef ZNET_WITH_DISCOVERY
    znd_shutdown();
#endif
#ifdef ZNET_WITH_PORTAL
    znpt_step();
#endif
}

void znht_reset(void) {
#ifdef ZNHT_TEST
    test_append_fail_at = 0xffffffffu;
#endif
    uint32_t s = lock_state();
    close_all_locked(true);
    for (uint8_t i = 0; i < ZO_SLOTS; ++i) {
        queue_clear_locked(i);
    }
    for (uint8_t i = 0; i < ZNHT_MAX_SERVERS; ++i) {
        release_server_entry_locked(i);
    }
    memset(&stats, 0, sizeof(stats));
    peer_cursor = 0;
    accept_cursor = 0;
    last_now = 0;
#ifdef ZNET_WITH_WS
    znws_clear_all();
#endif
    service_gen = znx_http_server_reset();
    step_pending = true;
    unlock_state(s);
#ifdef ZNET_WITH_DISCOVERY
    znd_reset();
#endif
#ifdef ZNET_WITH_PORTAL
    znpt_step();
#endif
}

void znht_owner_stopped(uint8_t slot, uint32_t generation) {
#ifdef ZNET_WITH_PORTAL
    znpt_owner_stopped(slot, generation);
#endif
    uint32_t s = lock_state();
    for (uint8_t i = 0; i < ZNHT_MAX_SERVERS; ++i) {
        if (servers[i].used && servers[i].obj != NULL && servers[i].obj->slot == slot &&
            servers[i].obj->owner_generation == generation) {
            server_close_locked(servers[i].obj, false, NULL);
            if (servers[i].used) {
                release_server_entry_locked(i);
            }
        }
    }
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        if (peers[i].used && peers[i].owner_slot == slot && peers[i].owner_generation == generation) {
            peer_request_abort_locked(&peers[i]);
        }
    }
    if (slot < ZO_SLOTS) {
        queue_clear_locked(slot);
    }
#ifdef ZNET_WITH_WS
    znws_owner_stopped(slot, generation);
#endif
    step_pending = true;
    unlock_state(s);
#ifdef ZNET_WITH_DISCOVERY
    znd_owner_stopped(slot, generation);
#endif
#ifdef ZNET_WITH_PORTAL
    znpt_step();
#endif
}

bool znht_step_pending(void) {
    uint32_t s = lock_state();
    bool pending = step_pending;
    unlock_state(s);
    return pending;
}

znht_stats_t znht_stats(void) {
    uint32_t s = lock_state();
    znht_stats_t copy = stats;
    unlock_state(s);
    return copy;
}

#ifdef ZNHT_TEST
// Test-only queue fill for the overflow path; production builds omit it.
uint32_t znht_test_fill_events(uint8_t slot, uint32_t generation, uint32_t count) {
    uint32_t pushed = 0;
    uint32_t s = lock_state();
    for (uint32_t i = 0; i < count; ++i) {
        http_event_t ev;
        memset(&ev, 0, sizeof(ev));
        ev.kind = 0;
        ev.owner_slot = slot;
        ev.owner_generation = generation;
        ev.server_slot = ZNHT_MAX_SERVERS;
        if (queue_push_locked(&ev)) {
            pushed++;
        }
    }
    unlock_state(s);
    return pushed;
}
#endif
