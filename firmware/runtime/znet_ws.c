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
    bool writable_queued;
} ws_peer_state_t;

// One shared payload pool for queued TEXT/BINARY events, four full messages
// (8 KiB) instead of 16 inline payloads per owner slot (~32 KiB per slot).
#define ZNWS_PAYLOAD_BLOCK 64u
#define ZNWS_PAYLOAD_BLOCKS 128u
#define ZNWS_PAYLOAD_BYTES (ZNWS_PAYLOAD_BLOCKS * ZNWS_PAYLOAD_BLOCK)
#define ZNWS_PAYLOAD_NONE 0xffffu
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
} ws_event_t;

typedef struct {
    ws_event_t items[ZNWS_EVENTS_MAX];
    uint8_t head;
    uint8_t count;
    uint8_t pinned;
    bool has_pinned;
} ws_queue_t;

static uint8_t ws_payload_pool[ZNWS_PAYLOAD_BYTES];
static uint8_t ws_payload_used[ZNWS_PAYLOAD_BLOCKS];
static ws_peer_state_t ws_peers[ZNHT_MAX_PEERS];
static ws_queue_t ws_queues[ZO_SLOTS];
MP_REGISTER_ROOT_POINTER(mp_obj_t znws_roots[ZO_SLOTS * ZNWS_EVENTS_MAX]);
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

// Removes the entry at offset from head, freeing its payload and root.
static void queue_drop_at_locked(uint8_t slot, uint8_t offset) {
    ws_queue_t *q = &ws_queues[slot];
    uint8_t at = (uint8_t)((q->head + offset) % ZNWS_EVENTS_MAX);
    payload_free_locked(&q->items[at]);
    MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + at] = MP_OBJ_NULL;
    for (uint8_t j = offset; j + 1u < q->count; ++j) {
        uint8_t from = (uint8_t)((q->head + j + 1u) % ZNWS_EVENTS_MAX);
        uint8_t to = (uint8_t)((q->head + j) % ZNWS_EVENTS_MAX);
        q->items[to] = q->items[from];
        MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + to] =
            MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + from];
    }
    uint8_t tail = (uint8_t)((q->head + q->count - 1u) % ZNWS_EVENTS_MAX);
    MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + tail] = MP_OBJ_NULL;
    q->count--;
    if (q->has_pinned) {
        if (offset == q->pinned) {
            q->has_pinned = false;
        } else if (offset < q->pinned) {
            q->pinned--;
        }
    }
}

static bool queue_push_locked(const ws_event_t *event, mp_obj_t source, bool control) {
    uint8_t slot = event->owner_slot;
    if (slot >= ZO_SLOTS || source == MP_OBJ_NULL) {
        return false;
    }
    ws_queue_t *q = &ws_queues[slot];
    if (q->count >= ZNWS_EVENTS_MAX) {
        if (!control) {
            return false;
        }
        // A control event must never be lost under data overflow: drop the
        // oldest queued data event to make room.
        uint8_t victim = ZNWS_EVENTS_MAX;
        for (uint8_t i = 0; i < q->count; ++i) {
            if (q->has_pinned && i == q->pinned) {
                continue;
            }
            uint8_t at = (uint8_t)((q->head + i) % ZNWS_EVENTS_MAX);
            uint8_t kind = q->items[at].kind;
            if (kind == ZNWS_EVENT_TEXT || kind == ZNWS_EVENT_BINARY) {
                victim = i;
                break;
            }
        }
        if (victim == ZNWS_EVENTS_MAX) {
            return false;
        }
        queue_drop_at_locked(slot, victim);
    }
    uint8_t at = (uint8_t)((q->head + q->count) % ZNWS_EVENTS_MAX);
    q->items[at] = *event;
    MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + at] = source;
    q->count++;
    return true;
}

static bool queue_push_control_locked(const ws_event_t *event, mp_obj_t source) {
    return queue_push_locked(event, source, true);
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
}

static bool queue_push_payload_locked(ws_event_t *event, mp_obj_t source, const uint8_t *data,
    uint32_t len) {
    uint16_t off = ZNWS_PAYLOAD_NONE;
    if (!payload_alloc_locked(len, &off)) {
        return false;
    }
    event->len = (uint16_t)len;
    event->payload_off = off;
    if (len > 0) {
        memcpy(&ws_payload_pool[off], data, len);
    }
    if (!queue_push_locked(event, source, false)) {
        payload_free_locked(event);
        return false;
    }
    return true;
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

static bool queue_writable_locked(ws_peer_state_t *st) {
    if (!st->active || st->writable_queued) {
        return false;
    }
    ws_event_t ev;
    memset(&ev, 0, sizeof(ev));
    ev.kind = ZNWS_EVENT_WRITABLE;
    ev.owner_slot = st->owner_slot;
    ev.owner_generation = st->owner_generation;
    ev.peer_slot = st->peer_slot;
    ev.peer_generation = st->peer_generation;
    ev.service = st->service;
    if (!queue_push_control_locked(&ev, st->obj)) {
        return false;
    }
    st->writable_queued = true;
    note_wake_locked(st->owner_slot, st->owner_generation);
    return true;
}

int32_t znws_open_locked(uint32_t service, uint8_t slot, uint32_t generation,
    uint8_t owner_slot, uint32_t owner_generation, uint8_t server_slot,
    uint32_t server_generation, const uint8_t *protocol, uint32_t protocol_len,
    mp_obj_t obj) {
    if (slot >= ZNHT_MAX_PEERS || server_slot >= ZNHT_MAX_SERVERS || owner_slot >= ZO_SLOTS) {
        return ZNWS_E_INVAL;
    }
    ws_peer_state_t *st = &ws_peers[slot];
    if (st->active) {
        return ZNWS_E_STATE;
    }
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
    st->writable_queued = false;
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
            if (queue_push_control_locked(&ev, source)) {
                note_wake_locked(st->owner_slot, st->owner_generation);
            }
        }
    }
    st->active = false;
    st->obj = MP_OBJ_NULL;
    st->writable_queued = false;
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

int32_t znws_read_locked(uint32_t service, uint8_t slot, uint32_t generation, uint32_t now,
    const uint8_t *input, uint32_t in_len, uint32_t *consumed) {
    ws_peer_state_t *st = peer_state_locked(service, slot, generation);
    if (st == NULL) {
        return ZNWS_E_STALE;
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
            st->writable_queued = false;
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
    }
    for (uint8_t i = 0; i < ZO_SLOTS; ++i) {
        queue_clear_slot_locked(i);
        ws_pending_signal[i].on = false;
    }
    memset(ws_payload_used, 0, sizeof(ws_payload_used));
}

// ---- event delivery ------------------------------------------------------

typedef struct {
    ws_event_t ev;
    mp_obj_t source;
    uint8_t index;
} ws_peek_t;

// Peeks the head deliverable event without removing it, discarding stale
// WRITABLE events and events for another owner generation. Called with the
// port lock held.
static bool queue_peek_locked(uint8_t slot, uint32_t generation, ws_peek_t *out, bool pin) {
    if (slot >= ZO_SLOTS) {
        return false;
    }
    ws_queue_t *q = &ws_queues[slot];
    while (q->count > 0) {
        uint8_t at = q->head;
        ws_event_t *ev = &q->items[at];
        mp_obj_t source = MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + at];
        if (ev->owner_slot != slot || ev->owner_generation != generation ||
            source == MP_OBJ_NULL) {
            payload_free_locked(ev);
            MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + at] = MP_OBJ_NULL;
            q->head = (uint8_t)((q->head + 1) % ZNWS_EVENTS_MAX);
            q->count--;
            continue;
        }
        if (ev->kind == ZNWS_EVENT_WRITABLE) {
            ws_peer_state_t *st = peer_state_locked(ev->service, ev->peer_slot,
                ev->peer_generation);
            if (st == NULL) {
                payload_free_locked(ev);
                MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + at] = MP_OBJ_NULL;
                q->head = (uint8_t)((q->head + 1) % ZNWS_EVENTS_MAX);
                q->count--;
                continue;
            }
        }
        if (pin) {
            q->pinned = 0;
            q->has_pinned = true;
        }
        out->ev = *ev;
        out->source = source;
        out->index = at;
        return true;
    }
    return false;
}

static void queue_pop_peek_locked(uint8_t slot, const ws_peek_t *peek) {
    ws_queue_t *q = &ws_queues[slot];
    payload_free_locked(&q->items[peek->index]);
    MP_STATE_VM(znws_roots)[slot * ZNWS_EVENTS_MAX + peek->index] = MP_OBJ_NULL;
    q->head = (uint8_t)((q->head + 1) % ZNWS_EVENTS_MAX);
    q->count--;
    q->has_pinned = false;
    if (peek->ev.kind == ZNWS_EVENT_WRITABLE) {
        ws_peer_state_t *st = peer_state_locked(peek->ev.service, peek->ev.peer_slot,
            peek->ev.peer_generation);
        if (st != NULL) {
            st->writable_queued = false;
        }
    }
}

static const qstr znws_event_fields[4] = {
    MP_QSTR_source, MP_QSTR_kind, MP_QSTR_value, MP_QSTR_error,
};

static mp_obj_t znws_make_record(mp_obj_t source, mp_int_t kind, mp_obj_t value) {
    mp_obj_t items[4] = { source, MP_OBJ_NEW_SMALL_INT(kind), value, MP_OBJ_NEW_SMALL_INT(0) };
    return mp_obj_new_attrtuple(znws_event_fields, 4, items);
}

mp_obj_t znws_append_events(uint8_t slot, uint32_t generation, mp_obj_t list, uint32_t limit) {
    size_t used = 0;
    mp_obj_t *items = NULL;
    mp_obj_list_get(list, &used, &items);
    if (used >= limit) {
        // Still re-signal only if a deliverable event remains; stale queued
        // events are discarded here and do not keep the watch awake.
        ws_peek_t peek;
        uint32_t s = lock_state();
        bool pending = slot < ZO_SLOTS && queue_peek_locked(slot, generation, &peek, false);
        unlock_state(s);
        if (pending) {
            signal_owner(slot, generation);
        }
        return list;
    }
    uint32_t room = limit - (uint32_t)used;
    uint8_t payload[ZNWS_MESSAGE_MAX];
    for (uint32_t done = 0; done < room; ++done) {
        ws_peek_t peek;
        uint32_t s = lock_state();
        bool have = queue_peek_locked(slot, generation, &peek, true);
        if (have && (peek.ev.kind == ZNWS_EVENT_TEXT || peek.ev.kind == ZNWS_EVENT_BINARY) &&
            peek.ev.len > 0) {
            memcpy(payload, &ws_payload_pool[peek.ev.payload_off], peek.ev.len);
        }
        unlock_state(s);
        if (!have) {
            break;
        }
        mp_obj_t value = mp_const_none;
        mp_obj_t record = MP_OBJ_NULL;
        nlr_buf_t nlr;
        if (nlr_push(&nlr) == 0) {
            if (peek.ev.kind == ZNWS_EVENT_TEXT) {
                value = mp_obj_new_str((const char *)payload, peek.ev.len);
            } else if (peek.ev.kind == ZNWS_EVENT_BINARY) {
                value = mp_obj_new_bytes(payload, peek.ev.len);
            }
            record = znws_make_record(peek.source, peek.ev.kind, value);
            mp_obj_list_append(list, record);
            nlr_pop();
        } else {
            // Leave the event queued and rooted; release the pin only.
            s = lock_state();
            if (slot < ZO_SLOTS && ws_queues[slot].has_pinned) {
                ws_queues[slot].has_pinned = false;
            }
            unlock_state(s);
            nlr_jump(nlr.ret_val);
        }
        s = lock_state();
        queue_pop_peek_locked(slot, &peek);
        unlock_state(s);
    }
    ws_peek_t peek;
    uint32_t s = lock_state();
    bool pending = slot < ZO_SLOTS && queue_peek_locked(slot, generation, &peek, false);
    unlock_state(s);
    if (pending) {
        signal_owner(slot, generation);
    }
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
    if (!self->open) {
        return mp_const_none;
    }
    uint32_t service = self->service;
    uint8_t slot = self->peer_slot;
    uint32_t gen = self->peer_generation;
    self->open = false;
    uint32_t s = lock_state();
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
