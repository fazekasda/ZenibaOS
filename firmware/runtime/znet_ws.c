// SPDX-License-Identifier: Apache-2.0
//
// The inbound WebSocket server binding of `znet` (task N72). znet_ws.h
// describes the guest API, the HTTP server hooks and the threading contract.
//
// This file owns the guest Peer objects, the bounded event queue and the
// per-peer-slot token state. It calls firmware/src/net/ffi/ws.rs for the N69
// handshake, N70 frame reader and N71 output state machines. The HTTP server
// keeps the same peer slot and PCB, and remains the only code that calls the
// transport from its core 0 step.

#include <stddef.h>
#include <string.h>

#include "py/mperrno.h"
#include "py/obj.h"
#include "py/objlist.h"
#include "py/objstr.h"
#include "py/objtuple.h"
#include "py/runtime.h"

#include "zeniba_ipc_py.h"
#include "zeniba_net_ops.h"
#include "zeniba_ops.h"
#include "znet_ws.h"

// The Rust FFI records and functions, firmware/src/net/ffi/ws.rs.
typedef struct {
    const uint8_t *ptr;
    uint32_t len;
} znws_zslice_t;

typedef struct {
    uint32_t consumed, event, len, flags;
} znws_zstep_t;

int32_t znx_ws_slot_free(uint32_t slot);
int32_t znx_ws_open(uint32_t service, uint32_t slot, uint32_t generation, uint32_t close_ms,
    uint32_t stall_ms);
int32_t znx_ws_invalidate(uint32_t service, uint32_t slot, uint32_t generation);
int32_t znx_ws_send_text(uint32_t service, uint32_t slot, uint32_t generation, const uint8_t *text,
    uint32_t len);
int32_t znx_ws_send_binary(uint32_t service, uint32_t slot, uint32_t generation, const uint8_t *data,
    uint32_t len);
int32_t znx_ws_close(uint32_t service, uint32_t slot, uint32_t generation, uint32_t code,
    const uint8_t *reason, uint32_t reason_len, uint32_t now);
int32_t znx_ws_feed(uint32_t service, uint32_t slot, uint32_t generation, uint32_t now,
    const uint8_t *input, uint32_t in_len, uint8_t *data_out, uint32_t data_cap, znws_zstep_t *out);
int32_t znx_ws_chunk(uint32_t service, uint32_t slot, uint32_t generation, uint8_t *out, uint32_t cap,
    uint32_t *out_len);
int32_t znx_ws_advance(uint32_t service, uint32_t slot, uint32_t generation, uint32_t took,
    uint32_t now, uint32_t *flags);
int32_t znx_ws_progress(uint32_t service, uint32_t slot, uint32_t generation);
int32_t znx_ws_blocked(uint32_t service, uint32_t slot, uint32_t generation, uint32_t now);
int32_t znx_ws_check(uint32_t service, uint32_t slot, uint32_t generation, uint32_t now);
int32_t znx_ws_upgrade_check(uint32_t service, uint32_t slot, uint32_t generation, uint32_t sequence,
    const uint8_t *path, uint32_t path_len, uint32_t use_request_path, const znws_zslice_t *hosts,
    uint32_t hosts_n, uint32_t origin_kind, const znws_zslice_t *origins, uint32_t origins_n,
    const znws_zslice_t *protocols, uint32_t protocols_n, uint8_t *out, uint32_t out_cap,
    uint32_t *out_len, uint8_t *proto_out, uint32_t proto_cap, uint32_t *proto_len);

typedef struct {
    mp_obj_base_t base;
    uint32_t service;
    uint32_t owner_generation;
    uint32_t server_generation;
    uint32_t peer_generation;
    uint8_t owner_slot;
    uint8_t server_slot;
    uint8_t peer_slot;
    bool open;
    bool has_protocol;
    uint8_t protocol_len;
    char protocol[65];
} znws_peer_obj_t;

typedef struct {
    bool active;
    uint32_t service;
    uint8_t owner_slot;
    uint32_t owner_generation;
    uint8_t server_slot;
    uint32_t server_generation;
    uint8_t peer_slot;
    uint32_t peer_generation;
    mp_obj_t obj;
    bool writable_pending;
    uint32_t writable_seq;
} ws_peer_state_t;

// One shared payload pool for queued TEXT/BINARY events, four full messages
// (8 KiB) instead of 16 inline payloads per owner slot (~32 KiB per slot).
#define ZNWS_PAYLOAD_BLOCK 64u
#define ZNWS_PAYLOAD_BLOCKS 128u
#define ZNWS_PAYLOAD_BYTES (ZNWS_PAYLOAD_BLOCKS * ZNWS_PAYLOAD_BLOCK)
#define ZNWS_PAYLOAD_NONE 0xffffu
// Closed peers pending delivery per owner. 32 entries cover far more than the
// five live peer slots; an upgrade reserves one slot per active peer so a
// CLOSED event can always be retained until the owner drains it.
#define ZNWS_CLOSED_MAX 32u
_Static_assert(ZNWS_PAYLOAD_BYTES >= 4u * ZNWS_MESSAGE_MAX, "payload pool too small");

typedef struct {
    uint8_t kind;
    uint8_t owner_slot;
    uint32_t owner_generation;
    uint8_t peer_slot;
    uint32_t peer_generation;
    uint32_t service;
    uint16_t len;
    uint16_t payload_off;
    uint32_t seq;
} ws_event_t;

typedef struct {
    ws_event_t items[ZNWS_EVENTS_MAX];
    uint8_t head;
    uint8_t count;
    // Slots reserved for data events popped by znws_append_events() and not
    // yet committed or requeued. Concurrent inbound data cannot take them.
    uint8_t reserved;
} ws_queue_t;

typedef struct {
    ws_event_t items[ZNWS_CLOSED_MAX];
    uint8_t head;
    uint8_t count;
    uint8_t reserved;
} ws_closed_queue_t;

static uint8_t ws_payload_pool[ZNWS_PAYLOAD_BYTES];
static uint8_t ws_payload_used[ZNWS_PAYLOAD_BLOCKS];
static ws_peer_state_t ws_peers[ZNHT_MAX_PEERS];
static ws_queue_t ws_queues[ZO_SLOTS];
static ws_closed_queue_t ws_closed_q[ZO_SLOTS];
static uint32_t ws_slot_epoch[ZO_SLOTS];
static uint32_t ws_seq;
#ifdef ZNHT_TEST
static uint32_t test_ws_append_fail_at = 0xffffffffu;
#endif
MP_REGISTER_ROOT_POINTER(mp_obj_t znws_roots[ZO_SLOTS * ZNWS_EVENTS_MAX]);
MP_REGISTER_ROOT_POINTER(mp_obj_t znws_closed_roots[ZO_SLOTS * ZNWS_CLOSED_MAX]);
MP_REGISTER_ROOT_POINTER(mp_obj_t znws_peer_roots[ZNHT_MAX_PEERS]);
MP_REGISTER_ROOT_POINTER(mp_obj_t znws_batch_roots[ZO_SLOTS * ZNWS_EVENTS_MAX]);
static struct {
    bool on;
    uint32_t generation;
} ws_pending_signal[ZO_SLOTS];

static uint32_t lock_state(void) {
    return zno_port_lock();
}

static void unlock_state(uint32_t state) {
    zno_port_unlock(state);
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

static void note_wake_locked(uint8_t slot, uint32_t generation) {
    if (slot < ZO_SLOTS) {
        ws_pending_signal[slot].on = true;
        ws_pending_signal[slot].generation = generation;
    }
}

static uint32_t next_seq_locked(void) {
    ws_seq++;
    if (ws_seq == 0) {
        ws_seq = 1;
    }
    return ws_seq;
}

// Wrap-safe ordering of uint32 event sequence numbers: a precedes b when the
// signed difference is negative. Used by both delivery and requeue.
static bool ws_seq_before_locked(uint32_t a, uint32_t b) {
    return (int32_t)(a - b) < 0;
}

void znws_deliver_signals(void) {
    bool on[ZO_SLOTS];
    uint32_t gens[ZO_SLOTS];
    uint32_t s = lock_state();
    for (uint8_t i = 0; i < ZO_SLOTS; ++i) {
        on[i] = ws_pending_signal[i].on;
        gens[i] = ws_pending_signal[i].generation;
        ws_pending_signal[i].on = false;
    }
    unlock_state(s);
    for (uint8_t i = 0; i < ZO_SLOTS; ++i) {
        if (on[i]) {
            signal_owner(i, gens[i]);
        }
    }
}

static bool payload_alloc_locked(uint32_t len, uint16_t *off) {
    if (len == 0) {
        *off = ZNWS_PAYLOAD_NONE;
        return true;
    }
    if (len > ZNWS_MESSAGE_MAX) {
        return false;
    }
    uint32_t blocks = (len + ZNWS_PAYLOAD_BLOCK - 1u) / ZNWS_PAYLOAD_BLOCK;
    uint32_t run = 0;
    for (uint32_t i = 0; i < ZNWS_PAYLOAD_BLOCKS; ++i) {
        if (ws_payload_used[i]) {
            run = 0;
            continue;
        }
        if (++run == blocks) {
            uint32_t start = i + 1u - blocks;
            for (uint32_t j = start; j <= i; ++j) {
                ws_payload_used[j] = 1;
            }
            *off = (uint16_t)(start * ZNWS_PAYLOAD_BLOCK);
            return true;
        }
    }
    return false;
}

static bool payload_can_alloc_locked(uint32_t len) {
    if (len == 0) {
        return true;
    }
    if (len > ZNWS_MESSAGE_MAX) {
        return false;
    }
    uint32_t blocks = (len + ZNWS_PAYLOAD_BLOCK - 1u) / ZNWS_PAYLOAD_BLOCK;
    uint32_t run = 0;
    for (uint32_t i = 0; i < ZNWS_PAYLOAD_BLOCKS; ++i) {
        if (ws_payload_used[i]) {
            run = 0;
            continue;
        }
        if (++run == blocks) {
            return true;
        }
    }
    return false;
}

static void payload_free_locked(const ws_event_t *ev) {
    if (ev->kind != ZNWS_EVENT_TEXT && ev->kind != ZNWS_EVENT_BINARY) {
        return;
    }
    if (ev->payload_off == ZNWS_PAYLOAD_NONE || ev->len == 0) {
        return;
    }
    uint32_t start = ev->payload_off / ZNWS_PAYLOAD_BLOCK;
    uint32_t blocks = ((uint32_t)ev->len + ZNWS_PAYLOAD_BLOCK - 1u) / ZNWS_PAYLOAD_BLOCK;
    for (uint32_t j = start; j < start + blocks && j < ZNWS_PAYLOAD_BLOCKS; ++j) {
        ws_payload_used[j] = 0;
    }
}

static bool queue_push_payload_locked(ws_event_t *event, mp_obj_t source, const uint8_t *data,
    uint32_t len) {
    uint8_t slot = event->owner_slot;
    if (slot >= ZO_SLOTS || source == MP_OBJ_NULL) {
        return false;
    }
    ws_queue_t *q = &ws_queues[slot];
    if (q->count + q->reserved >= ZNWS_EVENTS_MAX) {
        return false;
    }
    uint16_t off = ZNWS_PAYLOAD_NONE;
    if (!payload_alloc_locked(len, &off)) {
        return false;
    }
    event->len = (uint16_t)len;
    event->payload_off = off;
    event->seq = next_seq_locked();
    if (len > 0) {
        memcpy(&ws_payload_pool[off], data, len);
    }
    uint8_t at = (uint8_t)((q->head + q->count) % ZNWS_EVENTS_MAX);
    q->items[at] = *event;
    MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + at] = source;
    q->count++;
    return true;
}

static bool queue_requeue_front_locked(uint8_t slot, const ws_event_t *event, mp_obj_t source) {
    if (slot >= ZO_SLOTS) {
        return false;
    }
    ws_queue_t *q = &ws_queues[slot];
    if (q->reserved == 0 || q->count >= ZNWS_EVENTS_MAX) {
        return false;
    }
    q->head = (uint8_t)((q->head + ZNWS_EVENTS_MAX - 1u) % ZNWS_EVENTS_MAX);
    q->items[q->head] = *event;
    MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + q->head] = source;
    q->count++;
    q->reserved--;
    return true;
}

static bool closed_push_locked(uint8_t slot, const ws_event_t *event, mp_obj_t source) {
    if (slot >= ZO_SLOTS || source == MP_OBJ_NULL) {
        return false;
    }
    ws_closed_queue_t *cq = &ws_closed_q[slot];
    if (cq->count + cq->reserved >= ZNWS_CLOSED_MAX) {
        return false;
    }
    uint8_t at = (uint8_t)((cq->head + cq->count) % ZNWS_CLOSED_MAX);
    cq->items[at] = *event;
    MP_STATE_VM(znws_closed_roots)[slot * ZNWS_CLOSED_MAX + at] = source;
    cq->count++;
    return true;
}

static bool closed_requeue_front_locked(uint8_t slot, const ws_event_t *event, mp_obj_t source) {
    if (slot >= ZO_SLOTS) {
        return false;
    }
    ws_closed_queue_t *cq = &ws_closed_q[slot];
    if (cq->reserved == 0 || cq->count >= ZNWS_CLOSED_MAX) {
        return false;
    }
    cq->head = (uint8_t)((cq->head + ZNWS_CLOSED_MAX - 1u) % ZNWS_CLOSED_MAX);
    cq->items[cq->head] = *event;
    MP_STATE_VM(znws_closed_roots)[slot * ZNWS_CLOSED_MAX + cq->head] = source;
    cq->count++;
    cq->reserved--;
    return true;
}

static void queue_clear_slot_locked(uint8_t slot) {
    if (slot >= ZO_SLOTS) {
        return;
    }
    ws_queue_t *q = &ws_queues[slot];
    for (uint8_t i = 0; i < q->count; ++i) {
        uint8_t at = (uint8_t)((q->head + i) % ZNWS_EVENTS_MAX);
        payload_free_locked(&q->items[at]);
    }
    memset(q, 0, sizeof(*q));
    for (uint8_t i = 0; i < ZNWS_EVENTS_MAX; ++i) {
        MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + i] = MP_OBJ_NULL;
    }
    ws_closed_queue_t *cq = &ws_closed_q[slot];
    for (uint8_t i = 0; i < cq->count; ++i) {
        uint8_t at = (uint8_t)((cq->head + i) % ZNWS_CLOSED_MAX);
        MP_STATE_VM(znws_closed_roots)[slot * ZNWS_CLOSED_MAX + at] = MP_OBJ_NULL;
    }
    memset(cq, 0, sizeof(*cq));
    ws_slot_epoch[slot]++;
}

static ws_peer_state_t *peer_state_locked(uint32_t service, uint8_t slot, uint32_t generation) {
    if (slot >= ZNHT_MAX_PEERS) {
        return NULL;
    }
    ws_peer_state_t *st = &ws_peers[slot];
    if (!st->active || st->service != service || st->peer_generation != generation) {
        return NULL;
    }
    return st;
}

static uint8_t owner_active_peers_locked(uint8_t owner_slot) {
    uint8_t n = 0;
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        if (ws_peers[i].active && ws_peers[i].owner_slot == owner_slot) {
            n++;
        }
    }
    return n;
}

static bool queue_writable_locked(ws_peer_state_t *st) {
    if (!st->active || st->writable_pending || st->obj == MP_OBJ_NULL) {
        return false;
    }
    st->writable_pending = true;
    st->writable_seq = next_seq_locked();
    MP_STATE_VM(znws_peer_roots)[st->peer_slot] = st->obj;
    note_wake_locked(st->owner_slot, st->owner_generation);
    return true;
}

// One open needs a free peer slot, one reserved closed-ring entry for its
// future CLOSED event and room in the shared payload pool for a full message.
// Checked before the 101 commits so capacity refusal can still send HTTP 503.
static int32_t open_capacity_locked(uint8_t slot, uint8_t server_slot, uint8_t owner_slot) {
    if (slot >= ZNHT_MAX_PEERS || server_slot >= ZNHT_MAX_SERVERS || owner_slot >= ZO_SLOTS) {
        return ZNWS_E_INVAL;
    }
    if (ws_peers[slot].active) {
        return ZNWS_E_STATE;
    }
    ws_closed_queue_t *cq = &ws_closed_q[owner_slot];
    // One slot per active peer is reserved in the closed ring for its future
    // CLOSED event, so delivering a control event can never fail.
    if ((uint32_t)cq->count + cq->reserved + owner_active_peers_locked(owner_slot) >=
        ZNWS_CLOSED_MAX) {
        return ZNWS_E_FULL;
    }
    if (!payload_can_alloc_locked(ZNWS_MESSAGE_MAX)) {
        return ZNWS_E_FULL;
    }
    int32_t frc = znx_ws_slot_free(slot);
    if (frc != 0) {
        return frc;
    }
    return 0;
}

int32_t znws_open_locked(uint32_t service, uint8_t slot, uint32_t generation,
    uint8_t owner_slot, uint32_t owner_generation, uint8_t server_slot,
    uint32_t server_generation, const uint8_t *protocol, uint32_t protocol_len,
    mp_obj_t obj) {
    int32_t cap = open_capacity_locked(slot, server_slot, owner_slot);
    if (cap != 0) {
        return cap;
    }
    ws_peer_state_t *st = &ws_peers[slot];
    int32_t rc = znx_ws_open(service, slot, generation, ZNWS_CLOSE_MS, ZNWS_STALL_MS);
    if (rc != 0) {
        return rc;
    }
    memset(st, 0, sizeof(*st));
    st->active = true;
    st->service = service;
    st->peer_slot = slot;
    st->peer_generation = generation;
    st->owner_slot = owner_slot;
    st->owner_generation = owner_generation;
    st->server_slot = server_slot;
    st->server_generation = server_generation;
    st->obj = obj;
    st->writable_pending = false;
    (void)protocol;
    (void)protocol_len;
    (void)queue_writable_locked(st);
    return 0;
}

bool znws_peer_abort_locked(uint32_t service, uint8_t slot, uint32_t generation, bool emit_closed) {
    ws_peer_state_t *st = peer_state_locked(service, slot, generation);
    if (st == NULL) {
        return false;
    }
    mp_obj_t source = st->obj;
    (void)znx_ws_invalidate(service, slot, generation);
    if (source != MP_OBJ_NULL) {
        ((znws_peer_obj_t *)MP_OBJ_TO_PTR(source))->open = false;
        if (emit_closed) {
            ws_event_t ev;
            memset(&ev, 0, sizeof(ev));
            ev.kind = ZNWS_EVENT_CLOSED;
            ev.owner_slot = st->owner_slot;
            ev.owner_generation = st->owner_generation;
            ev.peer_slot = st->peer_slot;
            ev.peer_generation = st->peer_generation;
            ev.service = st->service;
            ev.seq = next_seq_locked();
            if (closed_push_locked(st->owner_slot, &ev, source)) {
                note_wake_locked(st->owner_slot, st->owner_generation);
            }
        }
    }
    st->active = false;
    st->obj = MP_OBJ_NULL;
    st->writable_pending = false;
    MP_STATE_VM(znws_peer_roots)[slot] = MP_OBJ_NULL;
    return true;
}

int32_t znws_check_locked(uint32_t service, uint8_t slot, uint32_t generation, uint32_t now) {
    if (peer_state_locked(service, slot, generation) == NULL) {
        return ZNWS_E_STALE;
    }
    return znx_ws_check(service, slot, generation, now);
}

int32_t znws_take_chunk_locked(uint32_t service, uint8_t slot, uint32_t generation,
    uint8_t *buf, uint32_t cap, uint32_t *out_len) {
    if (peer_state_locked(service, slot, generation) == NULL) {
        return ZNWS_E_STALE;
    }
    return znx_ws_chunk(service, slot, generation, buf, cap, out_len);
}

int32_t znws_send_result_locked(uint32_t service, uint8_t slot, uint32_t generation,
    uint32_t took, uint32_t now) {
    ws_peer_state_t *st = peer_state_locked(service, slot, generation);
    if (st == NULL) {
        return ZNWS_E_STALE;
    }
    uint32_t flags = 0;
    int32_t rc = znx_ws_advance(service, slot, generation, took, now, &flags);
    if (rc != 0) {
        return rc;
    }
    if ((flags & 1u) != 0 && (flags & 2u) != 0) {
        (void)queue_writable_locked(st);
    }
    return 0;
}

void znws_note_blocked_locked(uint32_t service, uint8_t slot, uint32_t generation, uint32_t now) {
    if (peer_state_locked(service, slot, generation) == NULL) {
        return;
    }
    (void)znx_ws_blocked(service, slot, generation, now);
}

void znws_note_progress_locked(uint32_t service, uint8_t slot, uint32_t generation) {
    if (peer_state_locked(service, slot, generation) == NULL) {
        return;
    }
    (void)znx_ws_progress(service, slot, generation);
}

int32_t znws_read_locked(uint32_t service, uint8_t slot, uint32_t generation, uint32_t now,
    const uint8_t *input, uint32_t in_len, uint32_t *consumed) {
    ws_peer_state_t *st = peer_state_locked(service, slot, generation);
    if (st == NULL) {
        return ZNWS_E_STALE;
    }
    // Backpressure: consume no input unless one data queue slot is free and
    // the payload pool can allocate a full ZNWS_MESSAGE_MAX run (32 contiguous
    // 64-byte blocks). This is conservative: a small text event, ping or
    // close frame is also backpressured while fragmented free space leaves up
    // to 2047 bytes free but no full-message run. The transport keeps reading
    // only once this peer's inbound bytes drain.
    ws_queue_t *q = &ws_queues[st->owner_slot];
    if ((uint32_t)q->count + q->reserved >= ZNWS_EVENTS_MAX ||
        !payload_can_alloc_locked(ZNWS_MESSAGE_MAX)) {
        *consumed = 0;
        return 0;
    }
    uint8_t payload[ZNWS_MESSAGE_MAX];
    znws_zstep_t step;
    memset(&step, 0, sizeof(step));
    int32_t rc = znx_ws_feed(service, slot, generation, now, input, in_len, payload,
        (uint32_t)sizeof(payload), &step);
    if (rc != 0) {
        return rc;
    }
    *consumed = step.consumed;
    if (step.event == 1 || step.event == 2) {
        if (step.len > ZNWS_MESSAGE_MAX) {
            return ZNWS_E_OUT;
        }
        ws_event_t ev;
        memset(&ev, 0, sizeof(ev));
        ev.kind = step.event == 1 ? ZNWS_EVENT_TEXT : ZNWS_EVENT_BINARY;
        ev.owner_slot = st->owner_slot;
        ev.owner_generation = st->owner_generation;
        ev.peer_slot = st->peer_slot;
        ev.peer_generation = st->peer_generation;
        ev.service = st->service;
        if (!queue_push_payload_locked(&ev, st->obj, payload, step.len)) {
            return ZNWS_E_FULL;
        }
        note_wake_locked(st->owner_slot, st->owner_generation);
    }
    return 0;
}

void znws_owner_stopped(uint8_t slot, uint32_t generation) {
    if (slot < ZO_SLOTS) {
        queue_clear_slot_locked(slot);
        ws_pending_signal[slot].on = false;
    }
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        ws_peer_state_t *st = &ws_peers[i];
        if (st->active && st->owner_slot == slot && st->owner_generation == generation) {
            (void)znx_ws_invalidate(st->service, i, st->peer_generation);
            if (st->obj != MP_OBJ_NULL) {
                ((znws_peer_obj_t *)MP_OBJ_TO_PTR(st->obj))->open = false;
            }
            st->active = false;
            st->obj = MP_OBJ_NULL;
            st->writable_pending = false;
            MP_STATE_VM(znws_peer_roots)[i] = MP_OBJ_NULL;
        }
    }
}

void znws_clear_all(void) {
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        ws_peer_state_t *st = &ws_peers[i];
        if (st->active) {
            (void)znx_ws_invalidate(st->service, i, st->peer_generation);
            if (st->obj != MP_OBJ_NULL) {
                ((znws_peer_obj_t *)MP_OBJ_TO_PTR(st->obj))->open = false;
            }
        }
        memset(st, 0, sizeof(*st));
        st->obj = MP_OBJ_NULL;
        MP_STATE_VM(znws_peer_roots)[i] = MP_OBJ_NULL;
    }
    for (uint8_t i = 0; i < ZO_SLOTS; ++i) {
        queue_clear_slot_locked(i);
        ws_pending_signal[i].on = false;
    }
    memset(ws_payload_used, 0, sizeof(ws_payload_used));
#ifdef ZNHT_TEST
    test_ws_append_fail_at = 0xffffffffu;
#endif
}

// ---- event delivery ------------------------------------------------------

typedef struct {
    ws_event_t ev;
    mp_obj_t source;
    uint8_t origin; // 0 data queue, 1 closed ring, 2 peer writable flag
} ws_done_t;

// Popped WS events stay here, with their payloads reserved and sources in
// znws_batch_roots, until modznet.c commits the whole znet.events() batch.
static ws_done_t ws_stage_done[ZO_SLOTS][ZNWS_EVENTS_MAX];
static uint32_t ws_stage_done_n[ZO_SLOTS];
static uint32_t ws_stage_epoch[ZO_SLOTS];
static bool ws_staged[ZO_SLOTS];

// Drops stale entries at the head of the data queue and the closed ring, for
// another owner generation or with a cleared root. Called under the lock.
static void ws_clean_heads_locked(uint8_t slot, uint32_t generation) {
    ws_queue_t *q = &ws_queues[slot];
    while (q->count > 0) {
        uint8_t at = q->head;
        ws_event_t *ev = &q->items[at];
        mp_obj_t source = MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + at];
        if (ev->owner_slot != slot || ev->owner_generation != generation ||
            source == MP_OBJ_NULL ||
            (ev->kind != ZNWS_EVENT_TEXT && ev->kind != ZNWS_EVENT_BINARY)) {
            payload_free_locked(ev);
            MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + at] = MP_OBJ_NULL;
            q->head = (uint8_t)((q->head + 1) % ZNWS_EVENTS_MAX);
            q->count--;
            continue;
        }
        break;
    }
    ws_closed_queue_t *cq = &ws_closed_q[slot];
    while (cq->count > 0) {
        uint8_t at = cq->head;
        ws_event_t *ev = &cq->items[at];
        mp_obj_t source = MP_STATE_VM(znws_closed_roots)[slot * ZNWS_CLOSED_MAX + at];
        if (ev->owner_slot != slot || ev->owner_generation != generation ||
            source == MP_OBJ_NULL || ev->kind != ZNWS_EVENT_CLOSED) {
            MP_STATE_VM(znws_closed_roots)[slot * ZNWS_CLOSED_MAX + at] = MP_OBJ_NULL;
            cq->head = (uint8_t)((cq->head + 1) % ZNWS_CLOSED_MAX);
            cq->count--;
            continue;
        }
        break;
    }
}

// Returns whether any deliverable event remains, cleaning stale heads. Does
// not remove a deliverable event. Called with the port lock held.
static bool ws_peek_deliverable_locked(uint8_t slot, uint32_t generation) {
    if (slot >= ZO_SLOTS) {
        return false;
    }
    ws_clean_heads_locked(slot, generation);
    if (ws_queues[slot].count > 0 || ws_closed_q[slot].count > 0) {
        return true;
    }
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        ws_peer_state_t *st = &ws_peers[i];
        if (st->active && st->owner_slot == slot && st->owner_generation == generation &&
            st->writable_pending && st->obj != MP_OBJ_NULL) {
            return true;
        }
    }
    return false;
}

// Pops the earliest deliverable event in sequence order, leaving its payload
// blocks allocated and moving its source root to the caller's batch array.
// Called with the port lock held.
static bool ws_pop_event_locked(uint8_t slot, uint32_t generation, ws_event_t *out,
    mp_obj_t *source_out, uint8_t *origin) {
    if (slot >= ZO_SLOTS) {
        return false;
    }
    ws_clean_heads_locked(slot, generation);
    ws_queue_t *q = &ws_queues[slot];
    ws_closed_queue_t *cq = &ws_closed_q[slot];
    ws_peer_state_t *wst = NULL;
    uint32_t wseq = 0;
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        ws_peer_state_t *st = &ws_peers[i];
        if (st->active && st->owner_slot == slot && st->owner_generation == generation &&
            st->writable_pending && st->obj != MP_OBJ_NULL) {
            if (wst == NULL || ws_seq_before_locked(st->writable_seq, wseq)) {
                wst = st;
                wseq = st->writable_seq;
            }
        }
    }
    int pick = -1;
    uint32_t min_seq = 0;
    if (q->count > 0) {
        pick = 0;
        min_seq = q->items[q->head].seq;
    }
    if (cq->count > 0 &&
        (pick < 0 || ws_seq_before_locked(cq->items[cq->head].seq, min_seq))) {
        pick = 1;
        min_seq = cq->items[cq->head].seq;
    }
    if (wst != NULL && (pick < 0 || ws_seq_before_locked(wseq, min_seq))) {
        pick = 2;
    }
    if (pick == 0) {
        uint8_t at = q->head;
        *out = q->items[at];
        *source_out = MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + at];
        MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + at] = MP_OBJ_NULL;
        q->head = (uint8_t)((q->head + 1) % ZNWS_EVENTS_MAX);
        q->count--;
        q->reserved++;
        *origin = 0;
        return true;
    }
    if (pick == 1) {
        uint8_t at = cq->head;
        *out = cq->items[at];
        *source_out = MP_STATE_VM(znws_closed_roots)[slot * ZNWS_CLOSED_MAX + at];
        MP_STATE_VM(znws_closed_roots)[slot * ZNWS_CLOSED_MAX + at] = MP_OBJ_NULL;
        cq->head = (uint8_t)((cq->head + 1) % ZNWS_CLOSED_MAX);
        cq->count--;
        cq->reserved++;
        *origin = 1;
        return true;
    }
    if (pick == 2) {
        memset(out, 0, sizeof(*out));
        out->kind = ZNWS_EVENT_WRITABLE;
        out->owner_slot = wst->owner_slot;
        out->owner_generation = wst->owner_generation;
        out->peer_slot = wst->peer_slot;
        out->peer_generation = wst->peer_generation;
        out->service = wst->service;
        out->seq = wst->writable_seq;
        wst->writable_pending = false;
        *source_out = MP_STATE_VM(znws_peer_roots)[wst->peer_slot];
        MP_STATE_VM(znws_peer_roots)[wst->peer_slot] = MP_OBJ_NULL;
        *origin = 2;
        return true;
    }
    return false;
}

static const qstr znws_event_fields[4] = {
    MP_QSTR_source, MP_QSTR_kind, MP_QSTR_value, MP_QSTR_error,
};

static mp_obj_t znws_make_record(mp_obj_t source, mp_int_t kind, mp_obj_t value) {
    mp_obj_t items[4] = { source, MP_OBJ_NEW_SMALL_INT(kind), value, MP_OBJ_NEW_SMALL_INT(0) };
    return mp_obj_new_attrtuple(znws_event_fields, 4, items);
}

#ifdef ZNHT_TEST
void znws_test_fail_append_after(uint32_t count) {
    test_ws_append_fail_at = count;
}
#endif

mp_obj_t znws_append_events_stage(uint8_t slot, uint32_t generation, mp_obj_t list, uint32_t limit) {
    size_t used = 0;
    mp_obj_t *items = NULL;
    mp_obj_list_get(list, &used, &items);
    if (slot >= ZO_SLOTS) {
        return list;
    }
    uint32_t s = lock_state();
    ws_staged[slot] = false;
    ws_stage_done_n[slot] = 0;
    bool pending_only = used >= limit && ws_peek_deliverable_locked(slot, generation);
    unlock_state(s);
    if (used >= limit) {
        // Still re-signal only if a deliverable event remains; stale queued
        // events are discarded here and do not keep the watch awake.
        if (pending_only) {
            signal_owner(slot, generation);
        }
        return list;
    }
    uint32_t room = limit - (uint32_t)used;
    ws_done_t done[ZNWS_EVENTS_MAX];
    uint32_t done_n = 0;
    s = lock_state();
    uint32_t epoch = ws_slot_epoch[slot];
    unlock_state(s);
    for (uint32_t i = 0; i < room && done_n < ZNWS_EVENTS_MAX; ++i) {
        ws_event_t ev;
        mp_obj_t source = MP_OBJ_NULL;
        uint8_t origin = 0;
        uint8_t payload[ZNWS_MESSAGE_MAX];
        s = lock_state();
        bool have = ws_pop_event_locked(slot, generation, &ev, &source, &origin);
        if (have) {
            if (ev.kind == ZNWS_EVENT_TEXT || ev.kind == ZNWS_EVENT_BINARY) {
                if (ev.len > 0) {
                    memcpy(payload, &ws_payload_pool[ev.payload_off], ev.len);
                }
            }
            done[done_n].ev = ev;
            done[done_n].source = source;
            done[done_n].origin = origin;
            MP_STATE_VM(znws_batch_roots)[slot * ZNWS_EVENTS_MAX + done_n] = source;
            done_n++;
        }
        unlock_state(s);
        if (!have) {
            break;
        }
        uint32_t cur = done_n - 1;
        ws_event_t *cev = &done[cur].ev;
        mp_obj_t value = mp_const_none;
        mp_obj_t record = MP_OBJ_NULL;
        bool valid = true;
        bool same_epoch = true;
        nlr_buf_t nlr;
        if (nlr_push(&nlr) == 0) {
#ifdef ZNHT_TEST
            if (cur == test_ws_append_fail_at) {
                test_ws_append_fail_at = 0xffffffffu;
                mp_raise_type(&mp_type_MemoryError);
            }
            znht_test_alloc_hook();
#endif
            if (cev->kind == ZNWS_EVENT_TEXT) {
                value = mp_obj_new_str((const char *)payload, cev->len);
            } else if (cev->kind == ZNWS_EVENT_BINARY) {
                value = mp_obj_new_bytes(payload, cev->len);
            }
            record = znws_make_record(done[cur].source, cev->kind, value);
            s = lock_state();
            same_epoch = ws_slot_epoch[slot] == epoch;
            valid = same_epoch;
            if (valid && origin == 2) {
                ws_peer_state_t *st = peer_state_locked(cev->service, cev->peer_slot,
                    cev->peer_generation);
                valid = st != NULL && st->active && st->owner_slot == slot &&
                    st->owner_generation == generation;
            }
            unlock_state(s);
            if (valid) {
                mp_obj_list_append(list, record);
                nlr_pop();
            } else {
                // The event became stale while the lock was dropped (owner
                // stop or a closed peer): drop this pop without wrapping the
                // queue and keep earlier records untouched.
                s = lock_state();
                MP_STATE_VM(znws_batch_roots)[slot * ZNWS_EVENTS_MAX + cur] = MP_OBJ_NULL;
                if (origin == 0) {
                    payload_free_locked(cev);
                    if (same_epoch) {
                        ws_queue_t *q = &ws_queues[slot];
                        if (q->reserved > 0) {
                            q->reserved--;
                        }
                    }
                } else if (origin == 1 && same_epoch) {
                    ws_closed_queue_t *cq = &ws_closed_q[slot];
                    if (cq->reserved > 0) {
                        cq->reserved--;
                    }
                }
                unlock_state(s);
                done_n--;
                nlr_pop();
                if (!same_epoch) {
                    break;
                }
                continue;
            }
        } else {
            // Requeue every event popped in this call, payloads and roots
            // intact, then re-signal the owner.
            s = lock_state();
            bool same = ws_slot_epoch[slot] == epoch;
            for (uint32_t k = done_n; k > 0; --k) {
                ws_done_t *d = &done[k - 1];
                mp_obj_t root = MP_STATE_VM(znws_batch_roots)[slot * ZNWS_EVENTS_MAX + k - 1];
                if (!same) {
                    if (d->origin == 0) {
                        payload_free_locked(&d->ev);
                    }
                    MP_STATE_VM(znws_batch_roots)[slot * ZNWS_EVENTS_MAX + k - 1] = MP_OBJ_NULL;
                    continue;
                }
                if (d->origin == 0) {
                    if (!queue_requeue_front_locked(slot, &d->ev, root)) {
                        payload_free_locked(&d->ev);
                    }
                } else if (d->origin == 1) {
                    (void)closed_requeue_front_locked(slot, &d->ev, root);
                } else {
                    ws_peer_state_t *st = peer_state_locked(d->ev.service, d->ev.peer_slot,
                        d->ev.peer_generation);
                    if (st != NULL && st->active && st->owner_slot == slot &&
                        st->owner_generation == generation) {
                        if (!st->writable_pending) {
                            st->writable_pending = true;
                            st->writable_seq = d->ev.seq;
                        } else if (ws_seq_before_locked(d->ev.seq, st->writable_seq)) {
                            st->writable_seq = d->ev.seq;
                        }
                        if (root != MP_OBJ_NULL) {
                            MP_STATE_VM(znws_peer_roots)[st->peer_slot] = root;
                        }
                    }
                }
                MP_STATE_VM(znws_batch_roots)[slot * ZNWS_EVENTS_MAX + k - 1] = MP_OBJ_NULL;
            }
            unlock_state(s);
            signal_owner(slot, generation);
            nlr_jump(nlr.ret_val);
        }
    }
    s = lock_state();
    bool same = ws_slot_epoch[slot] == epoch;
    if (same) {
        for (uint32_t i = 0; i < done_n; ++i) {
            ws_stage_done[slot][i] = done[i];
        }
        ws_stage_done_n[slot] = done_n;
        ws_stage_epoch[slot] = epoch;
        ws_staged[slot] = done_n > 0;
    } else {
        for (uint32_t i = 0; i < done_n; ++i) {
            ws_done_t *d = &done[i];
            MP_STATE_VM(znws_batch_roots)[slot * ZNWS_EVENTS_MAX + i] = MP_OBJ_NULL;
            if (d->origin == 0) {
                payload_free_locked(&d->ev);
            }
        }
        ws_staged[slot] = false;
        ws_stage_done_n[slot] = 0;
    }
    bool pending = ws_peek_deliverable_locked(slot, generation);
    unlock_state(s);
    if (pending) {
        signal_owner(slot, generation);
    }
    return list;
}

void znws_append_events_commit(uint8_t slot, uint32_t generation) {
    if (slot >= ZO_SLOTS || !ws_staged[slot]) {
        return;
    }
    ws_done_t *done = ws_stage_done[slot];
    uint32_t done_n = ws_stage_done_n[slot];
    uint32_t s = lock_state();
    bool same = ws_slot_epoch[slot] == ws_stage_epoch[slot];
    for (uint32_t i = 0; i < done_n; ++i) {
        ws_done_t *d = &done[i];
        MP_STATE_VM(znws_batch_roots)[slot * ZNWS_EVENTS_MAX + i] = MP_OBJ_NULL;
        if (!same) {
            if (d->origin == 0) {
                payload_free_locked(&d->ev);
            }
            continue;
        }
        if (d->origin == 0) {
            payload_free_locked(&d->ev);
            ws_queue_t *q = &ws_queues[slot];
            if (q->reserved > 0) {
                q->reserved--;
            }
        } else if (d->origin == 1) {
            ws_closed_queue_t *cq = &ws_closed_q[slot];
            if (cq->reserved > 0) {
                cq->reserved--;
            }
        }
    }
    ws_staged[slot] = false;
    ws_stage_done_n[slot] = 0;
    bool pending = ws_peek_deliverable_locked(slot, generation);
    unlock_state(s);
    if (pending) {
        signal_owner(slot, generation);
    }
}

void znws_append_events_rollback(uint8_t slot, uint32_t generation) {
    if (slot >= ZO_SLOTS || !ws_staged[slot]) {
        return;
    }
    ws_done_t *done = ws_stage_done[slot];
    uint32_t done_n = ws_stage_done_n[slot];
    uint32_t s = lock_state();
    bool same = ws_slot_epoch[slot] == ws_stage_epoch[slot];
    for (uint32_t k = done_n; k > 0; --k) {
        ws_done_t *d = &done[k - 1];
        mp_obj_t root = MP_STATE_VM(znws_batch_roots)[slot * ZNWS_EVENTS_MAX + k - 1];
        if (!same) {
            if (d->origin == 0) {
                payload_free_locked(&d->ev);
            }
            MP_STATE_VM(znws_batch_roots)[slot * ZNWS_EVENTS_MAX + k - 1] = MP_OBJ_NULL;
            continue;
        }
        if (d->origin == 0) {
            if (!queue_requeue_front_locked(slot, &d->ev, root)) {
                payload_free_locked(&d->ev);
            }
        } else if (d->origin == 1) {
            (void)closed_requeue_front_locked(slot, &d->ev, root);
        } else {
            ws_peer_state_t *st = peer_state_locked(d->ev.service, d->ev.peer_slot,
                d->ev.peer_generation);
            if (st != NULL && st->active && st->owner_slot == slot &&
                st->owner_generation == generation) {
                if (!st->writable_pending) {
                    st->writable_pending = true;
                    st->writable_seq = d->ev.seq;
                } else if (ws_seq_before_locked(d->ev.seq, st->writable_seq)) {
                    st->writable_seq = d->ev.seq;
                }
                if (root != MP_OBJ_NULL) {
                    MP_STATE_VM(znws_peer_roots)[st->peer_slot] = root;
                }
            }
        }
        MP_STATE_VM(znws_batch_roots)[slot * ZNWS_EVENTS_MAX + k - 1] = MP_OBJ_NULL;
    }
    ws_staged[slot] = false;
    ws_stage_done_n[slot] = 0;
    unlock_state(s);
    signal_owner(slot, generation);
}

mp_obj_t znws_append_events(uint8_t slot, uint32_t generation, mp_obj_t list, uint32_t limit) {
    znws_append_events_stage(slot, generation, list, limit);
    znws_append_events_commit(slot, generation);
    return list;
}

// ---- guest Peer object ---------------------------------------------------

static bool peer_live_locked(znws_peer_obj_t *self, ws_peer_state_t **out) {
    if (self->peer_slot >= ZNHT_MAX_PEERS) {
        return false;
    }
    ws_peer_state_t *st = &ws_peers[self->peer_slot];
    // The FFI slot token also checks self->peer_generation; this keeps the
    // common stale cases (closed, restarted) from reaching it at all.
    if (!st->active || st->service != self->service ||
        st->peer_slot != self->peer_slot ||
        st->owner_slot != self->owner_slot ||
        st->owner_generation != self->owner_generation ||
        st->server_slot != self->server_slot ||
        st->server_generation != self->server_generation) {
        return false;
    }
    *out = st;
    return true;
}

static void raise_ws_error(int32_t rc) {
    switch (rc) {
        case ZNWS_E_FULL:
            mp_raise_OSError(MP_EAGAIN);
        case ZNWS_E_TOO_BIG:
            mp_raise_ValueError(MP_ERROR_TEXT("message too long"));
        case ZNWS_E_INVAL:
            mp_raise_ValueError(MP_ERROR_TEXT("invalid argument"));
        case ZNWS_E_STALE:
        case ZNWS_E_STATE:
            mp_raise_OSError(MP_EBADF);
        default:
            mp_raise_OSError(MP_EIO);
    }
}

static void text_arg(mp_obj_t o, const uint8_t **p, size_t *len) {
    if (!mp_obj_is_str_or_bytes(o)) {
        mp_raise_TypeError(MP_ERROR_TEXT("str or bytes expected"));
    }
    GET_STR_DATA_LEN(o, data, n);
    *p = data;
    *len = n;
}

static void parse_list(mp_obj_t o, znws_zslice_t *out, uint32_t *count, const char *what) {
    if (o == mp_const_none) {
        *count = 0;
        return;
    }
    if (mp_obj_is_str_or_bytes(o)) {
        const uint8_t *ptr;
        size_t len;
        text_arg(o, &ptr, &len);
        out[0].ptr = ptr;
        out[0].len = (uint32_t)len;
        *count = 1;
        return;
    }
    size_t n = 0;
    mp_obj_t *items = NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_obj_get_array(o, &n, &items);
        nlr_pop();
    } else {
        mp_raise_TypeError(MP_ERROR_TEXT(what));
    }
    if (n > ZNWS_MAX_LIST) {
        mp_raise_ValueError(MP_ERROR_TEXT("at most 8 entries"));
    }
    for (size_t i = 0; i < n; ++i) {
        const uint8_t *ptr;
        size_t len;
        text_arg(items[i], &ptr, &len);
        out[i].ptr = ptr;
        out[i].len = (uint32_t)len;
    }
    *count = (uint32_t)n;
}

static void peer_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest);
static mp_obj_t peer_send_text(mp_obj_t self_in, mp_obj_t text);
static mp_obj_t peer_send_bytes(mp_obj_t self_in, mp_obj_t data);
static mp_obj_t peer_close(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args);
static mp_obj_t peer_del(mp_obj_t self_in);
static const mp_obj_fun_builtin_fixed_t peer_send_text_obj;
static const mp_obj_fun_builtin_fixed_t peer_send_bytes_obj;
static const mp_obj_fun_builtin_var_t peer_close_obj;
static const mp_obj_fun_builtin_fixed_t peer_del_obj;

static const mp_rom_map_elem_t peer_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___del__), MP_ROM_PTR(&peer_del_obj) },
    { MP_ROM_QSTR(MP_QSTR_send_text), MP_ROM_PTR(&peer_send_text_obj) },
    { MP_ROM_QSTR(MP_QSTR_send_bytes), MP_ROM_PTR(&peer_send_bytes_obj) },
    { MP_ROM_QSTR(MP_QSTR_close), MP_ROM_PTR(&peer_close_obj) },
};
static MP_DEFINE_CONST_DICT(peer_locals, peer_locals_table);

static MP_DEFINE_CONST_OBJ_TYPE(
    znws_peer_type,
    MP_QSTR_Peer,
    MP_TYPE_FLAG_NONE,
    attr, peer_attr,
    locals_dict, &peer_locals
    );

static void peer_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest) {
    if (dest[0] != MP_OBJ_NULL) {
        return;
    }
    znws_peer_obj_t *self = MP_OBJ_TO_PTR(self_in);
    if (attr == MP_QSTR_protocol) {
        if (self->has_protocol) {
            dest[0] = mp_obj_new_str(self->protocol, self->protocol_len);
        } else {
            dest[0] = mp_const_none;
        }
        return;
    }
    if (attr == MP_QSTR_closed) {
        uint32_t s = lock_state();
        bool closed = !self->open;
        unlock_state(s);
        dest[0] = mp_obj_new_bool(closed);
        return;
    }
    dest[1] = MP_OBJ_SENTINEL;
}

static void peer_require_owner(znws_peer_obj_t *self) {
    if (!owner_ok(self->owner_slot, self->owner_generation)) {
        mp_raise_OSError(MP_EBADF);
    }
}

static mp_obj_t peer_send_text(mp_obj_t self_in, mp_obj_t text) {
    znws_peer_obj_t *self = MP_OBJ_TO_PTR(self_in);
    peer_require_owner(self);
    if (!mp_obj_is_str(text)) {
        mp_raise_TypeError(MP_ERROR_TEXT("str expected"));
    }
    const uint8_t *data;
    size_t len;
    text_arg(text, &data, &len);
    if (len > ZNWS_MESSAGE_MAX) {
        mp_raise_ValueError(MP_ERROR_TEXT("message too long"));
    }
    uint32_t s = lock_state();
    ws_peer_state_t *st = NULL;
    if (!peer_live_locked(self, &st)) {
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    int32_t rc = znx_ws_send_text(self->service, self->peer_slot, self->peer_generation, data,
        (uint32_t)len);
    unlock_state(s);
    if (rc != 0) {
        raise_ws_error(rc);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(peer_send_text_obj, peer_send_text);

static mp_obj_t peer_send_bytes(mp_obj_t self_in, mp_obj_t data) {
    znws_peer_obj_t *self = MP_OBJ_TO_PTR(self_in);
    peer_require_owner(self);
    mp_buffer_info_t buf;
    mp_get_buffer_raise(data, &buf, MP_BUFFER_READ);
    if (buf.len > ZNWS_MESSAGE_MAX) {
        mp_raise_ValueError(MP_ERROR_TEXT("message too long"));
    }
    uint32_t s = lock_state();
    ws_peer_state_t *st = NULL;
    if (!peer_live_locked(self, &st)) {
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    int32_t rc = znx_ws_send_binary(self->service, self->peer_slot, self->peer_generation,
        buf.buf, (uint32_t)buf.len);
    unlock_state(s);
    if (rc != 0) {
        raise_ws_error(rc);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(peer_send_bytes_obj, peer_send_bytes);

static mp_obj_t peer_close(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum { ARG_code, ARG_reason };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_code, MP_ARG_INT, { .u_int = 1000 } },
        { MP_QSTR_reason, MP_ARG_OBJ, { .u_rom_obj = MP_ROM_NONE } },
    };
    mp_arg_val_t a[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args - 1, pos_args + 1, kw_args, MP_ARRAY_SIZE(allowed), allowed, a);
    int32_t code = a[ARG_code].u_int;
    if (code < 0 || code > 65535) {
        mp_raise_ValueError(MP_ERROR_TEXT("close code"));
    }
    const uint8_t *reason = (const uint8_t *)"";
    size_t reason_len = 0;
    if (a[ARG_reason].u_obj != mp_const_none) {
        if (!mp_obj_is_str(a[ARG_reason].u_obj)) {
            mp_raise_TypeError(MP_ERROR_TEXT("str expected"));
        }
        text_arg(a[ARG_reason].u_obj, &reason, &reason_len);
    }
    if (reason_len > ZNWS_MESSAGE_MAX) {
        mp_raise_ValueError(MP_ERROR_TEXT("close reason too long"));
    }
    znws_peer_obj_t *self = MP_OBJ_TO_PTR(pos_args[0]);
    peer_require_owner(self);
    uint32_t s = lock_state();
    ws_peer_state_t *st = NULL;
    if (!peer_live_locked(self, &st)) {
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    uint32_t now = znht_ws_now_locked();
    int32_t rc = znx_ws_close(self->service, self->peer_slot, self->peer_generation,
        (uint32_t)code, reason, (uint32_t)reason_len, now);
    unlock_state(s);
    if (rc != 0) {
        raise_ws_error(rc);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_KW(peer_close_obj, 1, peer_close);

static mp_obj_t peer_del(mp_obj_t self_in) {
    znws_peer_obj_t *self = MP_OBJ_TO_PTR(self_in);
    uint32_t s = lock_state();
    if (!self->open) {
        unlock_state(s);
        return mp_const_none;
    }
    uint32_t service = self->service;
    uint8_t slot = self->peer_slot;
    uint32_t gen = self->peer_generation;
    self->open = false;
    if (slot < ZNHT_MAX_PEERS) {
        ws_peer_state_t *st = &ws_peers[slot];
        if (st->active && st->service == service && st->peer_generation == gen &&
            st->owner_slot == self->owner_slot && st->owner_generation == self->owner_generation) {
            if (!znht_ws_peer_abort_request_locked(service, slot, gen, false)) {
                (void)znws_peer_abort_locked(service, slot, gen, false);
            }
        }
    }
    unlock_state(s);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(peer_del_obj, peer_del);

// ---- Request.upgrade_websocket -------------------------------------------

// Bodyless capacity refusal queued before any WebSocket state or 101 exists.
static const char znws_busy_reply[] =
    "HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";

static mp_obj_t znws_request_upgrade(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum { ARG_path, ARG_origin, ARG_protocols, ARG_hosts };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_path, MP_ARG_OBJ, { .u_rom_obj = MP_ROM_NONE } },
        { MP_QSTR_origin, MP_ARG_OBJ, { .u_rom_obj = MP_ROM_NONE } },
        { MP_QSTR_protocols, MP_ARG_OBJ, { .u_rom_obj = MP_ROM_NONE } },
        { MP_QSTR_hosts, MP_ARG_OBJ, { .u_rom_obj = MP_ROM_NONE } },
    };
    mp_arg_val_t a[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args - 1, pos_args + 1, kw_args, MP_ARRAY_SIZE(allowed), allowed, a);
    mp_obj_t request = pos_args[0];
    if (!znht_ws_request_owner_ok(request)) {
        mp_raise_OSError(MP_EBADF);
    }
    const uint8_t *path = NULL;
    size_t path_len = 0;
    uint32_t use_request_path = 1;
    if (a[ARG_path].u_obj != mp_const_none) {
        text_arg(a[ARG_path].u_obj, &path, &path_len);
        use_request_path = 0;
    }
    if (path_len > 256) {
        mp_raise_ValueError(MP_ERROR_TEXT("path too long"));
    }
    znws_zslice_t hosts[ZNWS_MAX_LIST];
    znws_zslice_t origins[ZNWS_MAX_LIST];
    znws_zslice_t protocols[ZNWS_MAX_LIST];
    uint32_t hosts_n = 0;
    uint32_t origins_n = 0;
    uint32_t protocols_n = 0;
    uint32_t origin_kind = 0;
    if (a[ARG_origin].u_obj != mp_const_none) {
        origin_kind = 2; // OriginPolicy::ListedOrAbsent
        parse_list(a[ARG_origin].u_obj, origins, &origins_n, "origin list");
    }
    parse_list(a[ARG_protocols].u_obj, protocols, &protocols_n, "protocols");
    parse_list(a[ARG_hosts].u_obj, hosts, &hosts_n, "hosts");

    znws_peer_obj_t *peer = mp_obj_malloc_with_finaliser(znws_peer_obj_t, &znws_peer_type);
    memset(&peer->service, 0, sizeof(*peer) - offsetof(znws_peer_obj_t, service));
    peer->open = false;

    uint8_t rbuf[512];
    uint8_t proto_buf[65];
    uint32_t rlen = 0;
    uint32_t plen = 0;
    uint32_t s = lock_state();
    znht_request_key_t key;
    if (!znht_ws_request_key_locked(request, &key)) {
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    int32_t rc = znx_ws_upgrade_check(key.service, key.peer_slot, key.peer_generation,
        key.sequence, path, (uint32_t)path_len, use_request_path, hosts, hosts_n, origin_kind,
        origins, origins_n, protocols, protocols_n, rbuf, (uint32_t)sizeof(rbuf), &rlen,
        proto_buf, (uint32_t)sizeof(proto_buf), &plen);
    if (rc < 0) {
        unlock_state(s);
        if (rc == ZNWS_E_STALE || rc == ZNWS_E_INVAL) {
            mp_raise_OSError(MP_EBADF);
        }
        mp_raise_OSError(MP_EIO);
    }
    if (rlen > sizeof(rbuf)) {
        unlock_state(s);
        mp_raise_OSError(MP_EIO);
    }
    if (rc == 1) {
        // Refusal: queue the native error status and close after it, with no
        // WebSocket state and no Peer object.
        bool committed = znht_ws_request_commit_locked(request, rbuf, rlen, false);
        unlock_state(s);
        if (!committed) {
            mp_raise_OSError(MP_EBADF);
        }
        return mp_const_none;
    }
    if (plen > sizeof(peer->protocol) || plen > 255) {
        unlock_state(s);
        mp_raise_OSError(MP_EIO);
    }
    int32_t cap = open_capacity_locked(key.peer_slot, key.server_slot, key.owner_slot);
    if (cap != 0) {
        // Capacity refusal before the 101 commits: queue 503 with a close, make
        // the Request stale and raise the documented errno.
        bool committed = znht_ws_request_commit_locked(request,
            (const uint8_t *)znws_busy_reply, (uint32_t)(sizeof(znws_busy_reply) - 1), false);
        unlock_state(s);
        if (!committed) {
            mp_raise_OSError(MP_EBADF);
        }
        mp_raise_OSError(MP_EAGAIN);
    }
    peer->service = key.service;
    peer->owner_generation = key.owner_generation;
    peer->server_generation = key.server_generation;
    peer->peer_generation = key.peer_generation;
    peer->owner_slot = key.owner_slot;
    peer->server_slot = key.server_slot;
    peer->peer_slot = key.peer_slot;
    peer->has_protocol = plen > 0;
    peer->protocol_len = (uint8_t)plen;
    if (plen > 0) {
        memcpy(peer->protocol, proto_buf, plen);
    }
    bool committed = znht_ws_request_commit_locked(request, rbuf, rlen, true);
    if (!committed) {
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    int32_t orc = znws_open_locked(key.service, key.peer_slot, key.peer_generation,
        key.owner_slot, key.owner_generation, key.server_slot, key.server_generation, proto_buf,
        plen, MP_OBJ_FROM_PTR(peer));
    if (orc != 0) {
        (void)znht_ws_peer_abort_request_locked(key.service, key.peer_slot, key.peer_generation,
            false);
        unlock_state(s);
        mp_raise_OSError(MP_EIO);
    }
    peer->open = true;
    unlock_state(s);
    znws_deliver_signals();
    return MP_OBJ_FROM_PTR(peer);
}
MP_DEFINE_CONST_FUN_OBJ_KW(znws_request_upgrade_obj, 1, znws_request_upgrade);
