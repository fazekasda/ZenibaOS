// SPDX-License-Identifier: Apache-2.0
//
// The mDNS / DNS-SD discovery binding of `znet` (task N76). znet_discovery.h
// describes the guest API, the port hooks, the events, the error mapping and
// the caller duties.
//
// This file owns the N74 publication table and the N75 browse table, one
// queue of discovery events per owner slot, and the core 0 step that drives
// both modules under the port (lwIP) lock. Guest calls on either core only
// validate, reserve capacity and publish work under zno_port_lock(); they
// never enter lwIP. znd_step() snapshots that work, releases the binding
// lock, runs the N74/N75 calls under the port lock, releases it, and applies
// the results under the binding lock again. The two locks never nest.

#include <stddef.h>
#include <string.h>

#include "py/mperrno.h"
#include "py/obj.h"
#include "py/objlist.h"
#include "py/objstr.h"
#include "py/objtuple.h"
#include "py/runtime.h"

#include "mdns_browse.h"
#include "mdns_publish.h"
#include "net_abi.h"
#include "zeniba_ipc_py.h"
#include "zeniba_net_ops.h"
#include "zeniba_ops.h"
#include "znet_discovery.h"
#include "znet_http_server.h"

#if !LWIP_MDNS_RESPONDER
#error "znet_discovery.c needs LWIP_MDNS_RESPONDER"
#endif
#if !LWIP_MDNS_SEARCH
#error "znet_discovery.c needs LWIP_MDNS_SEARCH"
#endif

// Instance name bound for advertisement, equal to ZN_MDNS_NAME_MAX.
#define ZND_NAME_MAX 60u

// ---- state -----------------------------------------------------------------

typedef struct {
    mp_obj_base_t base;
    uint8_t browse_slot; // index into browses[]
    uint8_t owner_slot;
    uint8_t open;        // the binding still holds the browse
    uint8_t closed;      // closed, invalidated or failed
    uint32_t record_generation;
    uint32_t owner_generation;
    uint32_t last_sequence;
    uint32_t last_overflow;
    char type[ZND_TYPE_MAX + 1];
} browse_obj_t;

typedef struct {
    uint8_t used;
    uint8_t start_pending;
    uint8_t end_pending;
    uint8_t end_silent;
    uint8_t started;
    uint8_t sync_waiter;
    uint8_t failed_wait; // core 0 start failed; record kept for the guest call
    uint8_t state_seen;  // last N74 service state reported
    uint8_t renames_seen;
    uint8_t owner_slot;
    uint8_t server_slot;
    uint8_t netif_index;
    uint16_t port;
    uint32_t listener;
    uint32_t generation; // record generation for revalidation
    uint32_t owner_generation;
    uint32_t server_generation;
    int32_t sync_status; // negative ZN_STATUS_* for the waiting guest call
    zn_identity_t id;
    mp_obj_t obj; // the Server object while live; not rooted here
    char instance[ZND_NAME_MAX + 1];
    char shown[ZND_STORED_NAME_MAX + 1];
    char type[ZND_TYPE_MAX + 1];
    uint8_t txt_len;
    uint8_t txt[ZND_TXT_BYTES];
} advert_rec_t;

typedef struct {
    uint8_t used;
    uint8_t start_pending;
    uint8_t end_pending;
    uint8_t end_silent;
    uint8_t end_invalidated; // ending event is BROWSE_INVALIDATED, else CLOSED
    uint8_t started;
    uint8_t sync_waiter;
    uint8_t failed_wait;
    uint8_t owner_slot;
    uint8_t netif_index;
    uint8_t live_entries; // entries tracked for REMOVED events
    uint8_t tracked[ZND_ENTRIES_MAX];
    uint8_t snapshot_valid;
    uint32_t generation;
    uint32_t owner_generation;
    int32_t sync_status;
    zn_identity_t id;
    mp_obj_t obj; // the Browse object while live; not rooted here
    char type[ZND_TYPE_MAX + 1];
    zn_mdns_browse_snapshot_t snap; // mirror of the N75 table
} browse_rec_t;

typedef union {
    zn_mdns_browse_result_t result;     // BROWSE_ADDED, BROWSE_CHANGED
    char name[ZND_STORED_NAME_MAX + 1]; // RENAMED, ADVERTISED, ADVERTISE_FAILED,
                                        // WITHDRAWN, BROWSE_REMOVED
    uint32_t count;                     // BROWSE_OVERFLOW
} disc_value_t;

typedef struct {
    uint8_t kind;       // ZND_EVENT_*
    uint8_t owner_slot;
    uint8_t value_kind; // 0 none, 1 name, 2 result, 3 count
    uint8_t reserved;
    uint32_t owner_generation;
    int32_t error; // 0 or a negative ZN_STATUS_*
    disc_value_t value;
} disc_event_t;

typedef struct {
    disc_event_t items[ZND_EVENTS_MAX];
    uint8_t head;
    uint8_t count;
    uint8_t reserved; // slots popped by znd_append_events(), not yet committed
    uint8_t future;   // slots reserved for ending events of live sources
} disc_queue_t;

MP_REGISTER_ROOT_POINTER(mp_obj_t znd_roots[ZO_SLOTS * ZND_EVENTS_MAX]);
MP_REGISTER_ROOT_POINTER(mp_obj_t znd_batch_roots[ZO_SLOTS * ZND_EVENTS_MAX]);
// A Browse whose close was requested is rooted until the step moves it into
// its CLOSED event, so dropping and collecting it first cannot lose the event.
MP_REGISTER_ROOT_POINTER(mp_obj_t znd_browse_sources[ZND_BROWSE_MAX]);

static const znd_port_t *znd_port;
static void *znd_ctx;
static zn_mdns_t znd_mdns;
static zn_mdns_browse_t znd_browser;
static bool znd_bound;
static uint32_t identity_seq;
static uint32_t next_rec_gen;
static advert_rec_t adverts[ZND_ADVERT_MAX];
static browse_rec_t browses[ZND_BROWSE_MAX];
static disc_queue_t queues[ZO_SLOTS];
static znd_stats_t stats;
static volatile bool step_hint;

#ifdef ZND_TEST
static uint32_t test_append_fail_at = 0xffffffffu;
void znd_test_fail_append_after(uint32_t count) {
    test_append_fail_at = count;
}
#endif

// ---- small helpers ---------------------------------------------------------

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
    return !current_instance(&cur_slot, &cur_gen) ||
           (cur_slot == slot && cur_gen == generation);
}

static void signal_owner(uint8_t slot, uint32_t generation) {
    uint32_t handle;
    if (slot < ZO_SLOTS && zno_watching(slot, generation, &handle)) {
        (void)zo_signal(handle);
    }
}

static bool on_core0(void) {
    return znd_port != NULL && znd_port->on_core0(znd_ctx);
}

static uint32_t next_identity_seq(void) {
    identity_seq = identity_seq + 1u == 0 ? 1u : identity_seq + 1u;
    return identity_seq;
}

static uint32_t next_generation(void) {
    next_rec_gen = next_rec_gen + 1u == 0 ? 1u : next_rec_gen + 1u;
    return next_rec_gen;
}

static int errno_for(zn_status_t st) {
    switch (st) {
        case ZN_STATUS_OK: return 0;
        case ZN_STATUS_INVALID: return MP_EINVAL;
        case ZN_STATUS_STALE: return MP_EBADF;
        case ZN_STATUS_BUSY: return MP_EBUSY;
        case ZN_STATUS_NO_SPACE: return MP_ENOMEM;
        case ZN_STATUS_CLOSED: return MP_ENODEV; // no interface or address
        case ZN_STATUS_WOULD_BLOCK: return MP_EAGAIN;
        case ZN_STATUS_CANCELLED: return MP_ECANCELED;
        default: return MP_EIO;
    }
}

static void raise_status(zn_status_t st) {
    mp_raise_OSError(errno_for(st));
}

// ---- validation ------------------------------------------------------------

static bool is_lower_alnum_dash(uint8_t c) {
    return (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-';
}

static char lower_ascii(uint8_t c) {
    return (char)(c >= 'A' && c <= 'Z' ? c + 32 : c);
}

static int strcasecmp_ascii(const char *a, const char *b) {
    while (*a != '\0' && *b != '\0') {
        char ca = lower_ascii((uint8_t)*a);
        char cb = lower_ascii((uint8_t)*b);
        if (ca != cb) {
            return (int)(unsigned char)ca - (int)(unsigned char)cb;
        }
        a++;
        b++;
    }
    return (int)(unsigned char)*a - (int)(unsigned char)*b;
}

static bool name_valid(const uint8_t *s, size_t n) {
    if (n == 0 || n > ZND_NAME_MAX) {
        return false;
    }
    if (s[0] == ' ' || s[n - 1] == ' ') {
        return false;
    }
    for (size_t i = 0; i < n; i++) {
        if (s[i] < 0x20 || s[i] > 0x7e || s[i] == '.') {
            return false;
        }
    }
    return true;
}

static bool host_name_valid(const char *s) {
    size_t n = 0;
    while (s[n] != '\0') {
        if (n == ZND_NAME_MAX) {
            return false;
        }
        char c = s[n];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
              (c >= '0' && c <= '9') || c == '-')) {
            return false;
        }
        n++;
    }
    return n != 0 && s[0] != '-' && s[n - 1] != '-';
}

// Accepts "_http" or "_http._tcp"; anything else, including "._udp", is
// refused. Writes the normalised base type to out (ZND_TYPE_MAX + 1 bytes)
// and returns its length, or 0.
static size_t service_type_valid(const uint8_t *s, size_t n, char *out) {
    if (n > 5 && memcmp(s + n - 5, "._tcp", 5) == 0) {
        n -= 5;
    } else if (n > 4 && memcmp(s + n - 4, "._udp", 4) == 0) {
        return 0;
    }
    if (n < 2 || n > ZND_TYPE_MAX || s[0] != '_' || s[1] == '-' || s[n - 1] == '-') {
        return 0;
    }
    for (size_t i = 1; i < n; i++) {
        if (!is_lower_alnum_dash(s[i])) {
            return 0;
        }
    }
    memcpy(out, s, n);
    out[n] = '\0';
    return n;
}

typedef struct {
    uint8_t buf[ZND_TXT_BYTES];
    uint8_t len;
    uint8_t items;
    uint8_t key_len[ZND_TXT_ITEMS];
    char key[ZND_TXT_ITEMS][ZND_TXT_KEY_MAX + 1];
} txt_builder_t;

// Validates and appends one item (content without its length byte).
static bool txt_add_item(txt_builder_t *tb, const uint8_t *item, size_t n) {
    if (n == 0 || n > ZND_TXT_ITEM_MAX || tb->items >= ZND_TXT_ITEMS ||
        (size_t)tb->len + 1u + n > ZND_TXT_BYTES) {
        return false;
    }
    size_t k = 0;
    while (k < n && item[k] != '=') {
        if (item[k] < 0x20 || item[k] > 0x7e) {
            return false;
        }
        k++;
    }
    if (k == 0 || k > ZND_TXT_KEY_MAX) {
        return false;
    }
    for (size_t v = k + 1; v < n; v++) {
        if (item[v] < 0x20 || item[v] == 0x7f) {
            return false;
        }
    }
    for (uint8_t i = 0; i < tb->items; i++) {
        if (tb->key_len[i] != (uint8_t)k) {
            continue;
        }
        bool same = true;
        for (size_t c = 0; c < k; c++) {
            if (lower_ascii((uint8_t)tb->key[i][c]) != lower_ascii(item[c])) {
                same = false;
                break;
            }
        }
        if (same) {
            return false;
        }
    }
    memcpy(tb->key[tb->items], item, k);
    tb->key[tb->items][k] = '\0';
    tb->key_len[tb->items] = (uint8_t)k;
    tb->buf[tb->len++] = (uint8_t)n;
    memcpy(tb->buf + tb->len, item, n);
    tb->len = (uint8_t)(tb->len + n);
    tb->items++;
    return true;
}

// Parses raw DNS-SD wire-form TXT through the same item checks.
static bool txt_add_wire(txt_builder_t *tb, const uint8_t *wire, size_t len) {
    if (len > ZND_TXT_BYTES) {
        return false;
    }
    size_t pos = 0;
    while (pos < len) {
        size_t n = wire[pos++];
        if (n == 0 || pos + n > len) {
            return false;
        }
        if (!txt_add_item(tb, wire + pos, n)) {
            return false;
        }
        pos += n;
    }
    return true;
}

static bool text_of(mp_obj_t o, const uint8_t **p, size_t *n) {
    if (mp_obj_is_str(o)) {
        size_t len = 0;
        const char *s = mp_obj_str_get_data(o, &len);
        *p = (const uint8_t *)s;
        *n = len;
        return true;
    }
    mp_buffer_info_t buf;
    if (mp_get_buffer(o, &buf, MP_BUFFER_READ)) {
        *p = (const uint8_t *)buf.buf;
        *n = buf.len;
        return true;
    }
    return false;
}

// Builds the wire-form TXT into out (ZND_TXT_BYTES) and sets *out_len.
// Raises TypeError/ValueError on a bad value.
static void build_txt(mp_obj_t txt, uint8_t *out, uint8_t *out_len) {
    txt_builder_t tb;
    memset(&tb, 0, sizeof(tb));
    if (txt == mp_const_none) {
        *out_len = 0;
        return;
    }
    if (mp_obj_is_dict_or_ordereddict(txt)) {
        mp_map_t *map = mp_obj_dict_get_map(txt);
        for (size_t i = 0; i < map->alloc; i++) {
            if (!mp_map_slot_is_filled(map, i)) {
                continue;
            }
            const uint8_t *kp;
            size_t kn;
            if (!text_of(map->table[i].key, &kp, &kn)) {
                mp_raise_TypeError(MP_ERROR_TEXT("txt key must be str or bytes"));
            }
            uint8_t item[ZND_TXT_ITEM_MAX];
            if (kn == 0 || kn > ZND_TXT_KEY_MAX || kn > sizeof(item)) {
                mp_raise_ValueError(MP_ERROR_TEXT("txt key 1..9"));
            }
            for (size_t c = 0; c < kn; c++) {
                if (kp[c] == '=') {
                    mp_raise_ValueError(MP_ERROR_TEXT("invalid txt"));
                }
            }
            memcpy(item, kp, kn);
            size_t item_len = kn;
            mp_obj_t val = map->table[i].value;
            if (val != mp_const_none) {
                const uint8_t *vp;
                size_t vn;
                if (!text_of(val, &vp, &vn)) {
                    mp_raise_TypeError(MP_ERROR_TEXT("txt value must be str or bytes"));
                }
                if (item_len + 1u + vn > sizeof(item)) {
                    mp_raise_ValueError(MP_ERROR_TEXT("txt item too long"));
                }
                item[item_len++] = '=';
                memcpy(item + item_len, vp, vn);
                item_len += vn;
            }
            if (!txt_add_item(&tb, item, item_len)) {
                mp_raise_ValueError(MP_ERROR_TEXT("invalid txt"));
            }
        }
        memcpy(out, tb.buf, tb.len);
        *out_len = tb.len;
        return;
    }
    mp_buffer_info_t wbuf;
    if (!mp_obj_is_str(txt) && mp_get_buffer(txt, &wbuf, MP_BUFFER_READ)) {
        const uint8_t *raw = (const uint8_t *)wbuf.buf;
        size_t raw_len = wbuf.len;
        if (!txt_add_wire(&tb, raw, raw_len)) {
            mp_raise_ValueError(MP_ERROR_TEXT("invalid txt"));
        }
        memcpy(out, tb.buf, tb.len);
        *out_len = tb.len;
        return;
    }
    mp_obj_iter_buf_t iter_buf;
    mp_obj_t iterable = mp_getiter(txt, &iter_buf);
    if (iterable == MP_OBJ_NULL) {
        mp_raise_TypeError(MP_ERROR_TEXT("txt must be None, dict, sequence or bytes"));
    }
    mp_obj_t item_obj;
    while ((item_obj = mp_iternext(iterable)) != MP_OBJ_STOP_ITERATION) {
        const uint8_t *ip;
        size_t in;
        if (!text_of(item_obj, &ip, &in)) {
            mp_raise_TypeError(MP_ERROR_TEXT("txt item must be str or bytes"));
        }
        if (!txt_add_item(&tb, ip, in)) {
            mp_raise_ValueError(MP_ERROR_TEXT("invalid txt"));
        }
    }
    memcpy(out, tb.buf, tb.len);
    *out_len = tb.len;
}

// ---- queue -----------------------------------------------------------------

static void queue_clear_events_locked(uint8_t slot) {
    disc_queue_t *q = &queues[slot];
    memset(q->items, 0, sizeof(q->items));
    q->head = 0;
    q->count = 0;
    q->reserved = 0;
    for (uint8_t i = 0; i < ZND_EVENTS_MAX; i++) {
        MP_STATE_VM(znd_roots)[slot * ZND_EVENTS_MAX + i] = MP_OBJ_NULL;
    }
}

static void queue_clear_locked(uint8_t slot) {
    queue_clear_events_locked(slot);
    queues[slot].future = 0;
}

// Drops stale events at the head for another owner generation or with a
// cleared root. Called under the binding lock.
static void queue_clean_locked(uint8_t slot, uint32_t generation) {
    disc_queue_t *q = &queues[slot];
    while (q->count > 0) {
        uint8_t at = q->head;
        disc_event_t *ev = &q->items[at];
        mp_obj_t root = MP_STATE_VM(znd_roots)[slot * ZND_EVENTS_MAX + at];
        if (ev->owner_slot != slot || ev->owner_generation != generation ||
            root == MP_OBJ_NULL) {
            MP_STATE_VM(znd_roots)[slot * ZND_EVENTS_MAX + at] = MP_OBJ_NULL;
            memset(ev, 0, sizeof(*ev));
            q->head = (uint8_t)((q->head + 1u) % ZND_EVENTS_MAX);
            q->count--;
            continue;
        }
        break;
    }
}

static bool queue_has_locked(uint8_t slot, uint32_t generation) {
    if (slot >= ZO_SLOTS) {
        return false;
    }
    queue_clean_locked(slot, generation);
    return queues[slot].count > 0;
}

static uint32_t queue_need_locked(uint8_t slot) {
    const disc_queue_t *q = &queues[slot];
    return (uint32_t)q->count + q->reserved + q->future;
}

static void queue_append_locked(uint8_t slot, const disc_event_t *ev, mp_obj_t source) {
    disc_queue_t *q = &queues[slot];
    uint8_t at = (uint8_t)((q->head + q->count) % ZND_EVENTS_MAX);
    q->items[at] = *ev;
    MP_STATE_VM(znd_roots)[slot * ZND_EVENTS_MAX + at] = source;
    q->count++;
}

static void queue_reserve_locked(uint8_t slot) {
    if (queues[slot].future < 255u) {
        queues[slot].future++;
    }
}

static void queue_unreserve_locked(uint8_t slot, uint32_t n) {
    while (n > 0 && queues[slot].future > 0) {
        queues[slot].future--;
        n--;
    }
}

// Pushes an ending event, consuming one reservation. Never dropped: the
// reservation keeps count + reserved + future within ZND_EVENTS_MAX.
static void queue_push_ending_locked(uint8_t slot, const disc_event_t *ev, mp_obj_t source) {
    queue_unreserve_locked(slot, 1);
    queue_append_locked(slot, ev, source);
}

// Pushes a data event when a slot beyond the reservations is free; returns
// false and counts the drop otherwise.
static bool queue_push_data_locked(uint8_t slot, const disc_event_t *ev, mp_obj_t source) {
    if (queue_need_locked(slot) >= ZND_EVENTS_MAX) {
        stats.data_dropped++;
        return false;
    }
    queue_append_locked(slot, ev, source);
    return true;
}

static bool queue_pop_locked(uint8_t slot, uint32_t generation, disc_event_t *ev,
                             mp_obj_t *source_out) {
    queue_clean_locked(slot, generation);
    disc_queue_t *q = &queues[slot];
    if (q->count == 0) {
        return false;
    }
    uint8_t at = q->head;
    *ev = q->items[at];
    *source_out = MP_STATE_VM(znd_roots)[slot * ZND_EVENTS_MAX + at];
    MP_STATE_VM(znd_roots)[slot * ZND_EVENTS_MAX + at] = MP_OBJ_NULL;
    memset(&q->items[at], 0, sizeof(q->items[at]));
    q->head = (uint8_t)((q->head + 1u) % ZND_EVENTS_MAX);
    q->count--;
    q->reserved++;
    return true;
}

static bool queue_requeue_front_locked(uint8_t slot, const disc_event_t *ev, mp_obj_t source) {
    disc_queue_t *q = &queues[slot];
    if (q->reserved == 0 || q->count >= ZND_EVENTS_MAX) {
        return false;
    }
    q->head = (uint8_t)((q->head + ZND_EVENTS_MAX - 1u) % ZND_EVENTS_MAX);
    q->items[q->head] = *ev;
    MP_STATE_VM(znd_roots)[slot * ZND_EVENTS_MAX + q->head] = source;
    q->count++;
    q->reserved--;
    return true;
}

typedef struct {
    bool on;
    uint32_t generation;
} wake_t;

static void wake_add(wake_t *wake, uint8_t slot, uint32_t generation) {
    if (slot < ZO_SLOTS && !wake[slot].on) {
        wake[slot].on = true;
        wake[slot].generation = generation;
    }
}

static disc_event_t make_event(uint8_t kind, uint8_t value_kind, uint8_t owner_slot,
                               uint32_t owner_generation, int32_t error) {
    disc_event_t ev;
    memset(&ev, 0, sizeof(ev));
    ev.kind = kind;
    ev.value_kind = value_kind;
    ev.owner_slot = owner_slot;
    ev.owner_generation = owner_generation;
    ev.error = error;
    return ev;
}

static void set_event_name(disc_event_t *ev, const char *name) {
    size_t n = strlen(name);
    if (n > ZND_STORED_NAME_MAX) {
        n = ZND_STORED_NAME_MAX;
    }
    memcpy(ev->value.name, name, n);
    ev->value.name[n] = '\0';
}

// ---- N74/N75 signals -------------------------------------------------------

// Both modules call the signal callback from inside responder callbacks,
// timers and our own calls, always under the port (lwIP) lock. Only the step
// hint is recorded here; the step reads the module state itself.
static void mdns_signal(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    (void)index;
    (void)generation;
    (void)flags;
    step_hint = true;
}

// ---- step: advertisement ---------------------------------------------------

enum {
    ADV_START = 1,
    ADV_END,
    ADV_POLL,
};

typedef struct {
    uint8_t action;
    uint8_t silent;
    uint8_t sync_waiter;
    uint8_t owner_slot;
    uint8_t netif_index;
    uint16_t port;
    uint32_t listener;
    uint32_t generation;
    uint32_t owner_generation;
    uint32_t seq;
    char instance[ZND_NAME_MAX + 1];
    char type[ZND_TYPE_MAX + 1];
    uint8_t txt_len;
    uint8_t txt[ZND_TXT_BYTES];
    zn_identity_t id;
    // results
    zn_status_t status;
    bool has_info;
    zn_mdns_info_t info;
    bool gone;      // N74 no longer tracks the owner (withdrawn)
    bool link_lost; // netif or listener went away
} adv_work_t;

static void apply_advert(const adv_work_t *w, wake_t *wake) {
    uint32_t s = lock_state();
    advert_rec_t *r = &adverts[0];
    if (!r->used || r->generation != w->generation) {
        unlock_state(s);
        return;
    }
    uint8_t slot = r->owner_slot;
    uint32_t ogen = r->owner_generation;
    mp_obj_t source = r->obj;
    bool wake_owner = false;

    switch (w->action) {
        case ADV_START:
            if (w->status == ZN_STATUS_OK) {
                r->started = 1;
                r->id = w->id;
                r->netif_index = w->netif_index;
                r->state_seen = ZN_MDNS_PROBING;
                r->renames_seen = 0;
                strcpy(r->shown, w->instance);
                stats.advertised++;
                step_hint = true;
            }
            if (r->end_pending) {
                // Closed, stopped or withdrawn while the start was in flight:
                // the next round ends it (withdrawing what N74 just accepted).
                if (r->sync_waiter) {
                    r->sync_waiter = 0;
                    if (w->status == ZN_STATUS_OK) {
                        r->sync_status = 0;
                    } else {
                        r->failed_wait = 1;
                        r->sync_status = w->status;
                    }
                }
                break;
            }
            if (w->status == ZN_STATUS_OK) {
                r->sync_status = 0;
                r->sync_waiter = 0;
            } else if (r->sync_waiter) {
                r->sync_status = w->status;
                r->failed_wait = 1;
                r->sync_waiter = 0;
            } else {
                r->used = 0;
                r->obj = MP_OBJ_NULL;
                stats.failed++;
                if (source != MP_OBJ_NULL) {
                    disc_event_t ev = make_event(ZND_EVENT_ADVERTISE_FAILED, 1, slot, ogen,
                                                 w->status);
                    set_event_name(&ev, w->instance);
                    queue_push_ending_locked(slot, &ev, source);
                    wake_owner = true;
                } else {
                    queue_unreserve_locked(slot, 1);
                }
            }
            break;
        case ADV_END:
            // The N74 release already ran on core 0. Recheck the silent flag
            // a closer or stop may have set while it ran.
            if (r->end_pending) {
                r->end_silent = 1;
                r->end_pending = 0;
            }
            r->used = 0;
            r->obj = MP_OBJ_NULL;
            stats.withdrawn++;
            if (w->silent || r->end_silent || source == MP_OBJ_NULL) {
                queue_unreserve_locked(slot, 1);
            } else {
                disc_event_t ev = make_event(ZND_EVENT_WITHDRAWN, 1, slot, ogen, 0);
                set_event_name(&ev, r->shown);
                queue_push_ending_locked(slot, &ev, source);
                wake_owner = true;
            }
            break;
        case ADV_POLL:
            if (r->end_pending) {
                // An end arrived while polling; the next round handles it.
                break;
            }
            if (w->gone || w->link_lost) {
                r->used = 0;
                r->obj = MP_OBJ_NULL;
                stats.withdrawn++;
                if (source == MP_OBJ_NULL) {
                    queue_unreserve_locked(slot, 1);
                } else {
                    disc_event_t ev = make_event(ZND_EVENT_WITHDRAWN, 1, slot, ogen, 0);
                    set_event_name(&ev, r->shown);
                    queue_push_ending_locked(slot, &ev, source);
                    wake_owner = true;
                }
                break;
            }
            if (w->has_info) {
                const zn_mdns_info_t *info = &w->info;
                if (info->service_state == ZN_MDNS_FAILED) {
                    r->used = 0;
                    r->obj = MP_OBJ_NULL;
                    stats.failed++;
                    if (source == MP_OBJ_NULL) {
                        queue_unreserve_locked(slot, 1);
                    } else {
                        disc_event_t ev = make_event(ZND_EVENT_ADVERTISE_FAILED, 1, slot, ogen, 0);
                        set_event_name(&ev, info->instance);
                        queue_push_ending_locked(slot, &ev, source);
                        wake_owner = true;
                    }
                    break;
                }
                if (info->service_renames != r->renames_seen ||
                    strcmp(info->instance, r->shown) != 0) {
                    r->renames_seen = info->service_renames;
                    strcpy(r->shown, info->instance);
                    stats.renames++;
                    disc_event_t ev = make_event(ZND_EVENT_RENAMED, 1, slot, ogen, 0);
                    set_event_name(&ev, r->shown);
                    if (queue_push_data_locked(slot, &ev, source)) {
                        wake_owner = true;
                    }
                }
                if (info->service_state == ZN_MDNS_ACTIVE) {
                    if (r->state_seen != ZN_MDNS_ACTIVE) {
                        r->state_seen = ZN_MDNS_ACTIVE;
                        disc_event_t ev = make_event(ZND_EVENT_ADVERTISED, 1, slot, ogen, 0);
                        set_event_name(&ev, r->shown);
                        if (queue_push_data_locked(slot, &ev, source)) {
                            wake_owner = true;
                        }
                    }
                } else if (info->service_state == ZN_MDNS_PROBING) {
                    r->state_seen = ZN_MDNS_PROBING;
                }
            }
            break;
        default:
            break;
    }
    if (wake_owner) {
        wake_add(wake, slot, ogen);
    }
    unlock_state(s);
}

// Runs one round for the advertisement. Returns true when there is still work.
static bool step_advert(wake_t *wake) {
    adv_work_t w;
    memset(&w, 0, sizeof(w));
    uint32_t s = lock_state();
    advert_rec_t *r = &adverts[0];
    if (!r->used) {
        unlock_state(s);
        return false;
    }
    w.generation = r->generation;
    w.owner_slot = r->owner_slot;
    w.owner_generation = r->owner_generation;
    w.listener = r->listener;
    w.port = r->port;
    w.id = r->id;
    w.netif_index = r->netif_index;
    if (r->end_pending) {
        w.action = ADV_END;
        w.silent = r->end_silent;
        r->end_pending = 0;
        r->start_pending = 0;
    } else if (r->start_pending && !r->started) {
        w.action = ADV_START;
        w.sync_waiter = r->sync_waiter;
        r->start_pending = 0;
        w.seq = next_identity_seq();
        memcpy(w.instance, r->instance, sizeof(w.instance));
        memcpy(w.type, r->type, sizeof(w.type));
        w.txt_len = r->txt_len;
        memcpy(w.txt, r->txt, sizeof(w.txt));
    } else if (r->started) {
        w.action = ADV_POLL;
    } else {
        unlock_state(s);
        return false;
    }
    unlock_state(s);

    // Phase B: N74 under the port (lwIP) lock.
    znd_port->lock(znd_ctx);
    if (w.action == ADV_START) {
        uint32_t vm = znd_port->vm_epoch(znd_ctx);
        uint32_t epoch = znd_port->interface_epoch(znd_ctx);
        uint8_t netif = znd_port->netif_index(znd_ctx);
        if (vm == 0 || epoch == 0 || netif == 0) {
            w.status = ZN_STATUS_CLOSED;
        } else {
            zn_tcp_listen_info_t linfo;
            memset(&linfo, 0, sizeof(linfo));
            struct netif *n = netif_get_by_index(netif);
            if (!znd_port->listener_info(znd_ctx, w.listener, &linfo) || n == NULL ||
                ip4_addr_isany_val(*netif_ip4_addr(n)) ||
                linfo.state != ZN_TCP_LISTEN_OPEN || linfo.port != w.port ||
                linfo.address != ip4_addr_get_u32(netif_ip4_addr(n))) {
                w.status = ZN_STATUS_STALE;
            } else {
                memset(&w.id, 0, sizeof(w.id));
                w.id.vm_epoch = vm;
                w.id.generation = w.owner_generation;
                w.id.interface_epoch = epoch;
                w.id.sequence = w.seq;
                w.id.index = 0;
                w.id.slot = w.owner_slot;
                w.netif_index = netif;
                w.status = zn_mdns_advertise(&znd_mdns, &w.id, epoch, netif, &linfo,
                                             w.instance, w.type, w.txt_len ? w.txt : NULL,
                                             w.txt_len);
            }
        }
    } else if (w.action == ADV_END) {
        if (w.id.sequence != 0) {
            (void)zn_mdns_release(&znd_mdns, &w.id);
        }
    } else if (w.action == ADV_POLL) {
        uint32_t epoch = znd_port->interface_epoch(znd_ctx);
        uint8_t netif = znd_port->netif_index(znd_ctx);
        (void)zn_mdns_interface(&znd_mdns, epoch);
        zn_mdns_info_t info;
        memset(&info, 0, sizeof(info));
        zn_status_t st = zn_mdns_info(&znd_mdns, &w.id, &info);
        struct netif *n = netif != 0 ? netif_get_by_index(netif) : NULL;
        if (st != ZN_STATUS_OK) {
            w.gone = true;
        } else if (n == NULL || ip4_addr_isany_val(*netif_ip4_addr(n)) ||
                   netif != w.netif_index) {
            (void)zn_mdns_release(&znd_mdns, &w.id);
            w.link_lost = true;
        } else {
            zn_tcp_listen_info_t linfo;
            memset(&linfo, 0, sizeof(linfo));
            if (!znd_port->listener_info(znd_ctx, w.listener, &linfo) ||
                linfo.state != ZN_TCP_LISTEN_OPEN || linfo.port != w.port ||
                linfo.address != ip4_addr_get_u32(netif_ip4_addr(n))) {
                (void)zn_mdns_release(&znd_mdns, &w.id);
                w.link_lost = true;
            } else {
                w.has_info = true;
                w.info = info;
                if (info.service_state == ZN_MDNS_FAILED) {
                    (void)zn_mdns_release(&znd_mdns, &w.id);
                }
            }
        }
    }
    znd_port->unlock(znd_ctx);

    apply_advert(&w, wake);

    uint32_t s2 = lock_state();
    advert_rec_t *r2 = &adverts[0];
    bool more = r2->used && (r2->end_pending || r2->start_pending);
    unlock_state(s2);
    return more;
}

// ---- step: browse ----------------------------------------------------------

enum {
    BR_START = 1,
    BR_END,
    BR_POLL,
};

typedef struct {
    uint8_t action;
    uint8_t silent;
    uint8_t invalidated;
    uint8_t slot;
    uint8_t owner_slot;
    uint8_t netif_index;
    uint32_t generation;
    uint32_t owner_generation;
    uint32_t seq;
    zn_identity_t id;
    char type[ZND_TYPE_MAX + 1];
    // results
    zn_status_t status;
    zn_mdns_browse_snapshot_t snap;
    bool has_snap;
    bool invalid;
} browse_work_t;

static int result_equal(const zn_mdns_browse_result_t *a, const zn_mdns_browse_result_t *b) {
    if (a->has_srv != b->has_srv || a->has_txt != b->has_txt || a->has_a != b->has_a ||
        a->port != b->port || a->txt_len != b->txt_len || a->address != b->address) {
        return 0;
    }
    if (strcmp(a->instance, b->instance) != 0 || strcmp(a->host, b->host) != 0) {
        return 0;
    }
    if (a->txt_len != 0 && memcmp(a->txt, b->txt, a->txt_len) != 0) {
        return 0;
    }
    return 1;
}

static int find_old_entry(const zn_mdns_browse_snapshot_t *snap, const char *instance) {
    for (uint8_t i = 0; i < snap->count && i < ZND_ENTRIES_MAX; i++) {
        if (strcasecmp_ascii(snap->entries[i].instance, instance) == 0) {
            return (int)i;
        }
    }
    return -1;
}

static browse_obj_t *browse_obj_of(mp_obj_t o) {
    return (browse_obj_t *)MP_OBJ_TO_PTR(o);
}

static browse_rec_t *browse_rec_by_obj_locked(browse_obj_t *obj) {
    if (obj->browse_slot >= ZND_BROWSE_MAX) {
        return NULL;
    }
    browse_rec_t *r = &browses[obj->browse_slot];
    if (!r->used || r->generation != obj->record_generation) {
        return NULL;
    }
    return r;
}

// Diffs the new snapshot against the mirror, queues events and updates the
// mirror. Called with the binding lock held.
static void apply_browse_snapshot_locked(browse_rec_t *r, const zn_mdns_browse_snapshot_t *ns,
                                         wake_t *wake) {
    uint8_t slot = r->owner_slot;
    uint32_t ogen = r->owner_generation;
    mp_obj_t source = r->obj;
    bool wake_owner = false;
    const zn_mdns_browse_snapshot_t *old = &r->snap;

    // Removed entries: present in the mirror, gone now.
    for (uint8_t i = 0; i < old->count && i < ZND_ENTRIES_MAX; i++) {
        if (find_old_entry(ns, old->entries[i].instance) >= 0) {
            continue;
        }
        if (!r->tracked[i]) {
            continue; // untracked entry: no ADDED was delivered, no REMOVED owed
        }
        r->tracked[i] = 0;
        if (r->live_entries > 0) {
            r->live_entries--;
        }
        stats.entries_removed++;
        if (source != MP_OBJ_NULL) {
            disc_event_t ev = make_event(ZND_EVENT_BROWSE_REMOVED, 1, slot, ogen, 0);
            set_event_name(&ev, old->entries[i].instance);
            queue_push_ending_locked(slot, &ev, source);
            wake_owner = true;
        } else {
            queue_unreserve_locked(slot, 1);
        }
    }
    uint8_t old_tracked[ZND_ENTRIES_MAX];
    memcpy(old_tracked, r->tracked, sizeof(old_tracked));
    uint8_t new_tracked[ZND_ENTRIES_MAX];
    memset(new_tracked, 0, sizeof(new_tracked));
    // Added or changed entries.
    for (uint8_t i = 0; i < ns->count && i < ZND_ENTRIES_MAX; i++) {
        const zn_mdns_browse_result_t *ne = &ns->entries[i];
        int oi = find_old_entry(old, ne->instance);
        if (oi >= 0 && result_equal(&old->entries[oi], ne)) {
            if (oi < (int)ZND_ENTRIES_MAX) {
                new_tracked[i] = old_tracked[oi];
            }
            continue;
        }
        bool tracked = (oi >= 0 && oi < (int)ZND_ENTRIES_MAX) ? old_tracked[oi] != 0 : false;
        if (oi < 0) {
            // New entry: reserve a removal slot and report ADDED, but only
            // when both fit; otherwise leave it untracked (results() still
            // lists it).
            stats.entries_added++;
            if (source != MP_OBJ_NULL && queue_need_locked(slot) + 1u < ZND_EVENTS_MAX) {
                queue_reserve_locked(slot);
                tracked = true;
                disc_event_t ev = make_event(ZND_EVENT_BROWSE_ADDED, 2, slot, ogen, 0);
                ev.value.result = *ne;
                if (!queue_push_data_locked(slot, &ev, source)) {
                    queue_unreserve_locked(slot, 1);
                    tracked = false;
                } else {
                    if (r->live_entries < 255u) {
                        r->live_entries++;
                    }
                    wake_owner = true;
                }
            }
            if (!tracked) {
                stats.untracked++;
            }
        } else {
            stats.entries_changed++;
            if (tracked && source != MP_OBJ_NULL) {
                disc_event_t ev = make_event(ZND_EVENT_BROWSE_CHANGED, 2, slot, ogen, 0);
                ev.value.result = *ne;
                if (queue_push_data_locked(slot, &ev, source)) {
                    wake_owner = true;
                }
            }
        }
        new_tracked[i] = tracked ? 1 : 0;
    }
    memcpy(r->tracked, new_tracked, sizeof(r->tracked));
    if (ns->overflow != old->overflow && source != MP_OBJ_NULL) {
        disc_event_t ev = make_event(ZND_EVENT_BROWSE_OVERFLOW, 3, slot, ogen, 0);
        ev.value.count = ns->overflow;
        if (queue_push_data_locked(slot, &ev, source)) {
            wake_owner = true;
        }
    }
    r->snap = *ns;
    r->snapshot_valid = 1;
    if (wake_owner) {
        wake_add(wake, slot, ogen);
    }
}

static void browse_end_record_locked(browse_rec_t *r, bool invalidated, bool silent,
                                     wake_t *wake) {
    uint8_t index = (uint8_t)(r - browses);
    uint8_t slot = r->owner_slot;
    uint32_t ogen = r->owner_generation;
    mp_obj_t source = r->obj;
    if (source != MP_OBJ_NULL) {
        browse_obj_t *obj = browse_obj_of(source);
        obj->open = 0;
        obj->closed = 1;
        obj->last_sequence = r->snap.sequence;
        obj->last_overflow = r->snap.overflow;
        obj->record_generation = 0;
    }
    r->used = 0;
    r->obj = MP_OBJ_NULL;
    queue_unreserve_locked(slot, r->live_entries);
    r->live_entries = 0;
    memset(r->tracked, 0, sizeof(r->tracked));
    if (silent || source == MP_OBJ_NULL) {
        queue_unreserve_locked(slot, 1);
    } else {
        disc_event_t ev = make_event(invalidated ? ZND_EVENT_BROWSE_INVALIDATED : ZNHT_EVENT_CLOSED,
                                     0, slot, ogen, 0);
        queue_push_ending_locked(slot, &ev, source);
        wake_add(wake, slot, ogen);
    }
    if (index < ZND_BROWSE_MAX) {
        MP_STATE_VM(znd_browse_sources)[index] = MP_OBJ_NULL;
    }
    if (invalidated) {
        stats.invalidated++;
    } else {
        stats.cancelled++;
    }
}

static void apply_browse(const browse_work_t *w, wake_t *wake) {
    uint32_t s = lock_state();
    browse_rec_t *r = &browses[w->slot];
    if (!r->used || r->generation != w->generation) {
        unlock_state(s);
        return;
    }
    uint8_t slot = r->owner_slot;
    uint32_t ogen = r->owner_generation;
    mp_obj_t source = r->obj;

    if (w->action == BR_START) {
        if (w->status == ZN_STATUS_OK) {
            r->started = 1;
            r->id = w->id;
            r->netif_index = w->netif_index;
            r->snap.sequence = 0;
            r->snap.overflow = 0;
            r->snap.count = 0;
            r->snapshot_valid = 1;
            memset(r->tracked, 0, sizeof(r->tracked));
            r->live_entries = 0;
            stats.browses++;
            step_hint = true;
        }
        if (r->end_pending) {
            // Closed or stopped while the start was in flight: the next round
            // cancels what N75 just started.
            if (r->sync_waiter) {
                r->sync_waiter = 0;
                if (w->status == ZN_STATUS_OK) {
                    r->sync_status = 0;
                } else {
                    r->failed_wait = 1;
                    r->sync_status = w->status;
                }
            }
            unlock_state(s);
            return;
        }
        if (w->status == ZN_STATUS_OK) {
            r->sync_status = 0;
            r->sync_waiter = 0;
        } else if (r->sync_waiter) {
            r->sync_status = w->status;
            r->failed_wait = 1;
            r->sync_waiter = 0;
        } else {
            if (source != MP_OBJ_NULL) {
                browse_obj_t *obj = browse_obj_of(source);
                obj->open = 0;
                obj->closed = 1;
                obj->last_sequence = 0;
                obj->last_overflow = 0;
                disc_event_t ev = make_event(ZNHT_EVENT_CLOSED, 0, slot, ogen, w->status);
                r->used = 0;
                r->obj = MP_OBJ_NULL;
                queue_push_ending_locked(slot, &ev, source);
                if (w->slot < ZND_BROWSE_MAX) {
                    MP_STATE_VM(znd_browse_sources)[w->slot] = MP_OBJ_NULL;
                }
                wake_add(wake, slot, ogen);
            } else {
                r->used = 0;
                if (w->slot < ZND_BROWSE_MAX) {
                    MP_STATE_VM(znd_browse_sources)[w->slot] = MP_OBJ_NULL;
                }
                queue_unreserve_locked(slot, 1);
            }
        }
        unlock_state(s);
        return;
    }

    if (w->action == BR_END) {
        if (r->end_pending) {
            r->end_silent = 1;
            r->end_pending = 0;
        }
        bool invalidated = w->invalidated || r->end_invalidated;
        bool silent = w->silent || r->end_silent;
        browse_end_record_locked(r, invalidated, silent, wake);
        unlock_state(s);
        return;
    }

    // BR_POLL
    if (r->end_pending) {
        unlock_state(s);
        return;
    }
    if (w->invalid) {
        browse_end_record_locked(r, true, false, wake);
        unlock_state(s);
        return;
    }
    if (w->has_snap) {
        apply_browse_snapshot_locked(r, &w->snap, wake);
    }
    unlock_state(s);
}

static bool step_browse(uint8_t index, wake_t *wake) {
    browse_work_t w;
    memset(&w, 0, sizeof(w));
    w.slot = index;
    uint32_t s = lock_state();
    browse_rec_t *r = &browses[index];
    if (!r->used) {
        unlock_state(s);
        return false;
    }
    w.generation = r->generation;
    w.owner_slot = r->owner_slot;
    w.owner_generation = r->owner_generation;
    w.id = r->id;
    w.netif_index = r->netif_index;
    if (r->end_pending) {
        w.action = BR_END;
        w.silent = r->end_silent;
        w.invalidated = r->end_invalidated;
        r->end_pending = 0;
        r->start_pending = 0;
    } else if (r->start_pending && !r->started) {
        w.action = BR_START;
        r->start_pending = 0;
        w.seq = next_identity_seq();
        memcpy(w.type, r->type, sizeof(w.type));
    } else if (r->started) {
        w.action = BR_POLL;
    } else {
        unlock_state(s);
        return false;
    }
    unlock_state(s);

    // Phase B: N75 under the port (lwIP) lock.
    znd_port->lock(znd_ctx);
    uint32_t vm = znd_port->vm_epoch(znd_ctx);
    uint32_t epoch = znd_port->interface_epoch(znd_ctx);
    uint8_t netif = znd_port->netif_index(znd_ctx);
    if (w.action == BR_START) {
        if (vm == 0 || epoch == 0 || netif == 0) {
            w.status = ZN_STATUS_CLOSED;
        } else {
            memset(&w.id, 0, sizeof(w.id));
            w.id.vm_epoch = vm;
            w.id.generation = w.owner_generation;
            w.id.interface_epoch = epoch;
            w.id.sequence = w.seq;
            w.id.index = (uint16_t)index;
            w.id.slot = w.owner_slot;
            w.netif_index = netif;
            w.status = zn_mdns_browse_start(&znd_browser, &w.id, epoch, netif, w.type);
        }
    } else if (w.action == BR_END) {
        if (w.id.sequence != 0) {
            (void)zn_mdns_browse_cancel(&znd_browser, &w.id);
        }
    } else {
        (void)zn_mdns_browse_interface(&znd_browser, epoch);
        memset(&w.snap, 0, sizeof(w.snap));
        zn_status_t st = zn_mdns_browse_snapshot(&znd_browser, &w.id, &w.snap);
        if (st != ZN_STATUS_OK) {
            w.invalid = true;
        } else if (epoch == 0 || netif == 0 || netif != w.netif_index) {
            (void)zn_mdns_browse_cancel(&znd_browser, &w.id);
            w.invalid = true;
        } else {
            w.has_snap = true;
        }
    }
    znd_port->unlock(znd_ctx);

    apply_browse(&w, wake);

    uint32_t s2 = lock_state();
    browse_rec_t *r2 = &browses[index];
    bool more = r2->used && (r2->end_pending || r2->start_pending);
    unlock_state(s2);
    return more;
}

// ---- core 0 step -----------------------------------------------------------

void znd_step(void) {
    if (!znd_bound || znd_port == NULL || !on_core0()) {
        return;
    }
    uint32_t s0 = lock_state();
    bool work = step_hint || adverts[0].used;
    for (uint8_t i = 0; !work && i < ZND_BROWSE_MAX; i++) {
        work = browses[i].used != 0;
    }
    unlock_state(s0);
    if (!work) {
        return;
    }
    step_hint = false;
    wake_t wake[ZO_SLOTS];
    memset(wake, 0, sizeof(wake));
    for (int round = 0; round < 4; round++) {
        bool more = false;
        if (step_advert(wake)) {
            more = true;
        }
        for (uint8_t i = 0; i < ZND_BROWSE_MAX; i++) {
            if (step_browse(i, wake)) {
                more = true;
            }
        }
        if (!more) {
            break;
        }
    }
    uint32_t s = lock_state();
    bool pending = false;
    if (adverts[0].used && (adverts[0].end_pending || adverts[0].start_pending)) {
        pending = true;
    }
    for (uint8_t i = 0; i < ZND_BROWSE_MAX; i++) {
        if (browses[i].used && (browses[i].end_pending || browses[i].start_pending)) {
            pending = true;
        }
    }
    // Signals raised by our own mDNS calls in this step are already
    // reflected in the polls above; keep the hint only for queued work.
    // Done under the binding lock so a guest call's hint cannot be lost.
    step_hint = pending;
    unlock_state(s);
    for (uint8_t slot = 0; slot < ZO_SLOTS; slot++) {
        if (wake[slot].on) {
            signal_owner(slot, wake[slot].generation);
        }
    }
}

bool znd_step_pending(void) {
    if (!znd_bound) {
        return false;
    }
    uint32_t s = lock_state();
    bool work = step_hint || adverts[0].used;
    for (uint8_t i = 0; !work && i < ZND_BROWSE_MAX; i++) {
        work = browses[i].used != 0;
    }
    unlock_state(s);
    return work;
}

znd_stats_t znd_stats(void) {
    uint32_t s = lock_state();
    znd_stats_t copy = stats;
    unlock_state(s);
    return copy;
}

void znd_link_published(const zn_link_snapshot_t *snapshot) {
    if (snapshot == NULL) {
        return;
    }
    // Any published change may carry a new interface epoch or phase.
    step_hint = true;
}

// ---- guest: Server.advertise / Server.withdraw -----------------------------

static mp_obj_t znd_server_advertise(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum { ARG_name, ARG_type, ARG_txt };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_name, MP_ARG_REQUIRED | MP_ARG_OBJ, { .u_obj = MP_OBJ_NULL } },
        { MP_QSTR_service_type, MP_ARG_REQUIRED | MP_ARG_OBJ, { .u_obj = MP_OBJ_NULL } },
        { MP_QSTR_txt, MP_ARG_OBJ, { .u_obj = mp_const_none } },
    };
    mp_arg_val_t a[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args - 1, pos_args + 1, kw_args, MP_ARRAY_SIZE(allowed), allowed, a);

    const uint8_t *np;
    size_t nn;
    if (!text_of(a[ARG_name].u_obj, &np, &nn)) {
        mp_raise_TypeError(MP_ERROR_TEXT("name must be str or bytes"));
    }
    if (!name_valid(np, nn)) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid instance name"));
    }
    const uint8_t *tp;
    size_t tn;
    if (!text_of(a[ARG_type].u_obj, &tp, &tn)) {
        mp_raise_TypeError(MP_ERROR_TEXT("service_type must be str or bytes"));
    }
    char type[ZND_TYPE_MAX + 1];
    if (service_type_valid(tp, tn, type) == 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid service type"));
    }
    uint8_t txt[ZND_TXT_BYTES];
    uint8_t txt_len = 0;
    build_txt(a[ARG_txt].u_obj, txt, &txt_len);

    uint8_t slot;
    uint32_t generation;
    if (!current_instance(&slot, &generation)) {
        mp_raise_ValueError(MP_ERROR_TEXT("system code must name an owner"));
    }

    uint32_t s = lock_state();
    if (!znd_bound || znd_port == NULL) {
        unlock_state(s);
        mp_raise_OSError(MP_ENODEV);
    }
    znd_server_ref_t ref;
    if (!znd_server_ref_locked(pos_args[0], &ref)) {
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    if (!ref.owned || !ref.open || !ref.listener_open) {
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    advert_rec_t *r = &adverts[0];
    if (r->used) {
        bool same_owner = r->owner_slot == slot && r->owner_generation == generation;
        unlock_state(s);
        mp_raise_OSError(same_owner ? MP_EBUSY : MP_ENOMEM);
    }
    if (queue_need_locked(slot) + 1u > ZND_EVENTS_MAX) {
        unlock_state(s);
        mp_raise_OSError(MP_ENOMEM);
    }
    memset(r, 0, sizeof(*r));
    r->used = 1;
    r->start_pending = 1;
    r->owner_slot = slot;
    r->owner_generation = generation;
    r->server_slot = ref.server_slot;
    r->server_generation = ref.server_generation;
    r->listener = ref.listener;
    r->port = ref.port;
    r->generation = next_generation();
    r->obj = pos_args[0];
    memcpy(r->instance, np, nn);
    r->instance[nn] = '\0';
    memcpy(r->shown, np, nn);
    r->shown[nn] = '\0';
    strcpy(r->type, type);
    r->txt_len = txt_len;
    if (txt_len != 0) {
        memcpy(r->txt, txt, txt_len);
    }
    r->sync_waiter = on_core0() ? 1 : 0;
    uint32_t gen = r->generation;
    queue_reserve_locked(slot);
    step_hint = true;
    unlock_state(s);

    if (!on_core0()) {
        return mp_const_none;
    }
    znd_step();
    s = lock_state();
    r = &adverts[0];
    bool have_outcome = r->used && r->generation == gen && r->sync_waiter == 0 &&
                        (r->failed_wait || r->started);
    int32_t st = r->sync_status;
    bool failed = r->failed_wait != 0;
    if (have_outcome && failed) {
        r->used = 0;
        r->obj = MP_OBJ_NULL;
        queue_unreserve_locked(slot, 1);
    } else if (r->used && r->generation == gen && r->sync_waiter) {
        // The step did not run; fall back to the asynchronous path.
        r->sync_waiter = 0;
    }
    unlock_state(s);
    if (have_outcome && failed) {
        raise_status((zn_status_t)st);
    }
    return mp_const_none;
}
MP_DEFINE_CONST_FUN_OBJ_KW(znd_server_advertise_obj, 1, znd_server_advertise);

static mp_obj_t znd_server_withdraw(mp_obj_t self_in) {
    uint32_t s = lock_state();
    if (!znd_bound || znd_port == NULL) {
        unlock_state(s);
        mp_raise_OSError(MP_ENODEV);
    }
    znd_server_ref_t ref;
    if (!znd_server_ref_locked(self_in, &ref)) {
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    if (!ref.owned) {
        unlock_state(s);
        mp_raise_OSError(MP_EBADF);
    }
    advert_rec_t *r = &adverts[0];
    if (r->used && r->server_slot == ref.server_slot &&
        r->server_generation == ref.server_generation) {
        r->end_pending = 1;
        r->end_silent = 1;
        r->start_pending = 0;
        r->sync_waiter = 0;
        step_hint = true;
    }
    unlock_state(s);
    if (on_core0()) {
        znd_step();
    }
    return mp_const_none;
}
MP_DEFINE_CONST_FUN_OBJ_1(znd_server_withdraw_obj, znd_server_withdraw);

void znd_server_closed_locked(uint8_t server_slot, uint32_t server_generation) {
    advert_rec_t *r = &adverts[0];
    if (!r->used || r->server_slot != server_slot ||
        r->server_generation != server_generation) {
        return;
    }
    r->end_pending = 1;
    r->end_silent = 1;
    r->start_pending = 0;
    r->sync_waiter = 0;
    r->obj = MP_OBJ_NULL;
    step_hint = true;
}

mp_obj_t znd_server_advertisement(uint8_t server_slot, uint32_t server_generation) {
    char name[ZND_STORED_NAME_MAX + 1];
    uint8_t state = 0;
    bool have = false;
    uint32_t s = lock_state();
    advert_rec_t *r = &adverts[0];
    if (r->used && !r->end_pending && r->server_slot == server_slot &&
        r->server_generation == server_generation && (r->started || r->start_pending)) {
        have = true;
        if (r->started) {
            size_t n = strlen(r->shown);
            if (n > ZND_STORED_NAME_MAX) {
                n = ZND_STORED_NAME_MAX;
            }
            memcpy(name, r->shown, n);
            name[n] = '\0';
            state = r->state_seen == ZN_MDNS_ACTIVE ? 2 : 1;
        } else {
            size_t n = strlen(r->instance);
            if (n > ZND_STORED_NAME_MAX) {
                n = ZND_STORED_NAME_MAX;
            }
            memcpy(name, r->instance, n);
            name[n] = '\0';
            state = 0;
        }
    }
    unlock_state(s);
    if (!have) {
        return mp_const_none;
    }
    const char *label = state == 2 ? "announced" : (state == 1 ? "probing" : "pending");
    mp_obj_t items[2] = {mp_obj_new_str(name, strlen(name)),
                         mp_obj_new_str(label, strlen(label))};
    return mp_obj_new_tuple(2, items);
}

// ---- guest: znet.browse ----------------------------------------------------

static mp_obj_t build_result_tuple(const zn_mdns_browse_result_t *e);

static void browse_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest);
static mp_obj_t browse_del(mp_obj_t self_in);
static mp_obj_t browse_close(mp_obj_t self_in);
static mp_obj_t browse_enter(mp_obj_t self_in);
static mp_obj_t browse_exit(size_t n_args, const mp_obj_t *args);
static mp_obj_t browse_results(mp_obj_t self_in);

static MP_DEFINE_CONST_FUN_OBJ_1(browse_del_obj, browse_del);
static MP_DEFINE_CONST_FUN_OBJ_1(browse_close_obj, browse_close);
static MP_DEFINE_CONST_FUN_OBJ_1(browse_enter_obj, browse_enter);
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(browse_exit_obj, 1, 4, browse_exit);
static MP_DEFINE_CONST_FUN_OBJ_1(browse_results_obj, browse_results);

static const mp_rom_map_elem_t browse_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___del__), MP_ROM_PTR(&browse_del_obj) },
    { MP_ROM_QSTR(MP_QSTR___enter__), MP_ROM_PTR(&browse_enter_obj) },
    { MP_ROM_QSTR(MP_QSTR___exit__), MP_ROM_PTR(&browse_exit_obj) },
    { MP_ROM_QSTR(MP_QSTR_close), MP_ROM_PTR(&browse_close_obj) },
    { MP_ROM_QSTR(MP_QSTR_results), MP_ROM_PTR(&browse_results_obj) },
};
static MP_DEFINE_CONST_DICT(browse_locals, browse_locals_table);

static MP_DEFINE_CONST_OBJ_TYPE(
    znd_browse_type,
    MP_QSTR_Browse,
    MP_TYPE_FLAG_NONE,
    attr, browse_attr,
    locals_dict, &browse_locals
    );

static void browse_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest) {
    if (dest[0] != MP_OBJ_NULL) {
        return;
    }
    browse_obj_t *self = browse_obj_of(self_in);
    if (!owner_ok(self->owner_slot, self->owner_generation)) {
        mp_raise_OSError(MP_EBADF);
    }
    uint32_t s = lock_state();
    browse_rec_t *r = browse_rec_by_obj_locked(self);
    bool live = r != NULL && r->started;
    uint32_t sequence = live ? r->snap.sequence : self->last_sequence;
    uint32_t overflow = live ? r->snap.overflow : self->last_overflow;
    uint8_t count = live ? r->snap.count : 0;
    bool closed = self->closed != 0;
    unlock_state(s);
    switch (attr) {
        case MP_QSTR_service_type:
            dest[0] = mp_obj_new_str(self->type, strlen(self->type));
            return;
        case MP_QSTR_sequence:
            dest[0] = mp_obj_new_int_from_uint(sequence);
            return;
        case MP_QSTR_overflow:
            dest[0] = mp_obj_new_int_from_uint(overflow);
            return;
        case MP_QSTR_count:
            dest[0] = MP_OBJ_NEW_SMALL_INT(count);
            return;
        case MP_QSTR_closed:
            dest[0] = mp_obj_new_bool(closed);
            return;
        default:
            dest[1] = MP_OBJ_SENTINEL;
            return;
    }
}

static mp_obj_t browse_results(mp_obj_t self_in) {
    browse_obj_t *self = browse_obj_of(self_in);
    if (!owner_ok(self->owner_slot, self->owner_generation)) {
        mp_raise_OSError(MP_EBADF);
    }
    zn_mdns_browse_snapshot_t snap;
    memset(&snap, 0, sizeof(snap));
    uint32_t s = lock_state();
    browse_rec_t *r = browse_rec_by_obj_locked(self);
    if (r != NULL && r->started) {
        snap = r->snap;
    }
    unlock_state(s);
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (uint8_t i = 0; i < snap.count && i < ZND_ENTRIES_MAX; i++) {
        mp_obj_list_append(list, build_result_tuple(&snap.entries[i]));
    }
    return list;
}

static mp_obj_t browse_close(mp_obj_t self_in) {
    browse_obj_t *self = browse_obj_of(self_in);
    if (!owner_ok(self->owner_slot, self->owner_generation)) {
        mp_raise_OSError(MP_EBADF);
    }
    uint32_t s = lock_state();
    if (!self->open) {
        unlock_state(s);
        return mp_const_none;
    }
    self->open = 0;
    self->closed = 1;
    browse_rec_t *r = browse_rec_by_obj_locked(self);
    if (r != NULL && self->browse_slot < ZND_BROWSE_MAX) {
        MP_STATE_VM(znd_browse_sources)[self->browse_slot] = MP_OBJ_FROM_PTR(self);
    }
    if (r != NULL) {
        r->end_pending = 1;
        r->end_silent = 0;
        r->end_invalidated = 0;
        r->start_pending = 0;
        step_hint = true;
    }
    unlock_state(s);
    if (on_core0()) {
        znd_step();
    }
    return mp_const_none;
}

static mp_obj_t browse_del(mp_obj_t self_in) {
    browse_obj_t *self = browse_obj_of(self_in);
    uint32_t s = lock_state();
    browse_rec_t *r = browse_rec_by_obj_locked(self);
    if (self->open) {
        self->open = 0;
        self->closed = 1;
        if (r != NULL) {
            r->end_pending = 1;
            r->end_silent = 1;
            r->end_invalidated = 0;
            r->start_pending = 0;
            if (r->obj == self_in) {
                r->obj = MP_OBJ_NULL;
            }
            step_hint = true;
        }
    }
    unlock_state(s);
    return mp_const_none;
}

static mp_obj_t browse_enter(mp_obj_t self_in) {
    return self_in;
}

static mp_obj_t browse_exit(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    return browse_close(args[0]);
}

static mp_obj_t znd_browse(mp_obj_t type_in) {
    const uint8_t *tp;
    size_t tn;
    if (!text_of(type_in, &tp, &tn)) {
        mp_raise_TypeError(MP_ERROR_TEXT("service_type must be str or bytes"));
    }
    char type[ZND_TYPE_MAX + 1];
    if (service_type_valid(tp, tn, type) == 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid service type"));
    }
    uint8_t slot;
    uint32_t generation;
    if (!current_instance(&slot, &generation)) {
        mp_raise_ValueError(MP_ERROR_TEXT("system code must name an owner"));
    }
    browse_obj_t *obj = mp_obj_malloc_with_finaliser(browse_obj_t, &znd_browse_type);
    memset(&obj->browse_slot, 0, sizeof(*obj) - offsetof(browse_obj_t, browse_slot));
    obj->owner_slot = slot;
    obj->owner_generation = generation;
    obj->closed = 1;
    obj->open = 0;
    memcpy(obj->type, type, sizeof(obj->type));

    uint32_t s = lock_state();
    if (!znd_bound || znd_port == NULL) {
        unlock_state(s);
        mp_raise_OSError(MP_ENODEV);
    }
    for (uint8_t i = 0; i < ZND_BROWSE_MAX; i++) {
        if (browses[i].used && browses[i].owner_slot == slot &&
            browses[i].owner_generation == generation) {
            unlock_state(s);
            mp_raise_OSError(MP_EBUSY);
        }
    }
    uint8_t index = ZND_BROWSE_MAX;
    for (uint8_t i = 0; i < ZND_BROWSE_MAX; i++) {
        if (!browses[i].used) {
            index = i;
            break;
        }
    }
    if (index == ZND_BROWSE_MAX) {
        unlock_state(s);
        mp_raise_OSError(MP_ENOMEM);
    }
    // Reserve one ending slot for the browse and headroom for its eight
    // possible entries.
    if (queue_need_locked(slot) + 1u + ZND_ENTRIES_MAX > ZND_EVENTS_MAX) {
        unlock_state(s);
        mp_raise_OSError(MP_ENOMEM);
    }
    browse_rec_t *r = &browses[index];
    memset(r, 0, sizeof(*r));
    r->used = 1;
    r->start_pending = 1;
    r->owner_slot = slot;
    r->owner_generation = generation;
    r->generation = next_generation();
    r->obj = MP_OBJ_FROM_PTR(obj);
    strcpy(r->type, type);
    r->sync_waiter = on_core0() ? 1 : 0;
    uint32_t gen = r->generation;
    obj->browse_slot = index;
    obj->record_generation = gen;
    obj->open = 1;
    obj->closed = 0;
    queue_reserve_locked(slot);
    step_hint = true;
    unlock_state(s);

    if (!on_core0()) {
        return MP_OBJ_FROM_PTR(obj);
    }
    znd_step();
    s = lock_state();
    r = &browses[index];
    bool have_outcome = r->used && r->generation == gen && r->sync_waiter == 0 &&
                        (r->failed_wait || r->started);
    int32_t st = r->sync_status;
    bool failed = r->failed_wait != 0;
    if (have_outcome && failed) {
        r->used = 0;
        r->obj = MP_OBJ_NULL;
        queue_unreserve_locked(slot, 1);
        obj->open = 0;
        obj->closed = 1;
        obj->record_generation = 0;
    } else if (r->used && r->generation == gen && r->sync_waiter) {
        r->sync_waiter = 0;
    }
    unlock_state(s);
    if (have_outcome && failed) {
        raise_status((zn_status_t)st);
    }
    return MP_OBJ_FROM_PTR(obj);
}
MP_DEFINE_CONST_FUN_OBJ_1(znd_browse_obj, znd_browse);

// ---- lifecycle -------------------------------------------------------------

// Withdraws every live record through N74/N75. Runs on core 0 with no locks
// held.
static void withdraw_all(void) {
    if (znd_port == NULL) {
        return;
    }
    znd_port->lock(znd_ctx);
    if (adverts[0].started) {
        (void)zn_mdns_release(&znd_mdns, &adverts[0].id);
    }
    for (uint8_t i = 0; i < ZND_BROWSE_MAX; i++) {
        if (browses[i].started) {
            (void)zn_mdns_browse_cancel(&znd_browser, &browses[i].id);
        }
    }
    uint32_t vm = znd_port->vm_epoch(znd_ctx);
    if (vm != 0) {
        (void)zn_mdns_reset(&znd_mdns, vm);
        (void)zn_mdns_browse_reset(&znd_browser, vm);
    }
    znd_port->unlock(znd_ctx);
}

static void clear_state_locked(bool reset_stats) {
    memset(adverts, 0, sizeof(adverts));
    memset(browses, 0, sizeof(browses));
    for (uint8_t i = 0; i < ZND_BROWSE_MAX; i++) {
        MP_STATE_VM(znd_browse_sources)[i] = MP_OBJ_NULL;
    }
    for (uint8_t slot = 0; slot < ZO_SLOTS; slot++) {
        queue_clear_locked(slot);
    }
    if (reset_stats) {
        memset(&stats, 0, sizeof(stats));
    }
}

void znd_reset(void) {
    if (znd_bound && znd_port != NULL && on_core0()) {
        withdraw_all();
        uint32_t s = lock_state();
        clear_state_locked(true);
        step_hint = false;
        unlock_state(s);
        return;
    }
    uint32_t s = lock_state();
    if (znd_bound && znd_port != NULL) {
        if (adverts[0].used) {
            adverts[0].end_pending = 1;
            adverts[0].end_silent = 1;
            adverts[0].start_pending = 0;
            adverts[0].sync_waiter = 0;
        }
        for (uint8_t i = 0; i < ZND_BROWSE_MAX; i++) {
            if (browses[i].used) {
                browses[i].end_pending = 1;
                browses[i].end_silent = 1;
                browses[i].start_pending = 0;
                browses[i].sync_waiter = 0;
                browses[i].obj = MP_OBJ_NULL;
            }
            MP_STATE_VM(znd_browse_sources)[i] = MP_OBJ_NULL;
        }
        for (uint8_t slot = 0; slot < ZO_SLOTS; slot++) {
            queue_clear_events_locked(slot);
        }
        step_hint = true;
    } else {
        clear_state_locked(true);
    }
    unlock_state(s);
}

void znd_shutdown(void) {
    if (znd_bound && znd_port != NULL && on_core0()) {
        withdraw_all();
        uint32_t s = lock_state();
        clear_state_locked(false);
        step_hint = false;
        unlock_state(s);
        return;
    }
    znd_reset();
}

void znd_owner_stopped(uint8_t slot, uint32_t generation) {
    if (slot >= ZO_SLOTS) {
        return;
    }
    uint32_t s = lock_state();
    if (adverts[0].used && adverts[0].owner_slot == slot &&
        adverts[0].owner_generation == generation) {
        adverts[0].end_pending = 1;
        adverts[0].end_silent = 1;
        adverts[0].start_pending = 0;
        adverts[0].sync_waiter = 0;
        adverts[0].obj = MP_OBJ_NULL;
    }
    for (uint8_t i = 0; i < ZND_BROWSE_MAX; i++) {
        browse_rec_t *r = &browses[i];
        if (r->used && r->owner_slot == slot && r->owner_generation == generation) {
            if (r->obj != MP_OBJ_NULL) {
                browse_obj_t *obj = browse_obj_of(r->obj);
                obj->open = 0;
                obj->closed = 1;
            }
            r->end_pending = 1;
            r->end_silent = 1;
            r->start_pending = 0;
            r->sync_waiter = 0;
            r->obj = MP_OBJ_NULL;
            MP_STATE_VM(znd_browse_sources)[i] = MP_OBJ_NULL;
        }
    }
    queue_clear_events_locked(slot);
    step_hint = true;
    unlock_state(s);
    if (znd_bound && znd_port != NULL && on_core0()) {
        znd_step();
    }
}

bool znd_bind(const znd_port_t *port, void *ctx, const char *default_host) {
    if (port == NULL) {
        if (znd_bound && znd_port != NULL && on_core0()) {
            withdraw_all();
        }
        uint32_t s = lock_state();
        clear_state_locked(false);
        znd_bound = false;
        znd_port = NULL;
        znd_ctx = NULL;
        step_hint = false;
        unlock_state(s);
        return true;
    }
    if (port->lock == NULL || port->unlock == NULL || port->vm_epoch == NULL ||
        port->interface_epoch == NULL || port->netif_index == NULL ||
        port->listener_info == NULL || port->on_core0 == NULL ||
        default_host == NULL || !host_name_valid(default_host)) {
        return false;
    }
    if (znd_bound && znd_port != NULL && on_core0()) {
        withdraw_all();
    }
    uint32_t s = lock_state();
    clear_state_locked(true);
    znd_port = port;
    znd_ctx = ctx;
    znd_bound = true;
    identity_seq = 0;
    next_rec_gen = 0;
    unlock_state(s);
    port->lock(ctx);
    zn_status_t a = zn_mdns_init(&znd_mdns, default_host, mdns_signal, NULL);
    zn_status_t b = zn_mdns_browse_init(&znd_browser, mdns_signal, NULL);
    port->unlock(ctx);
    return a == ZN_STATUS_OK && b == ZN_STATUS_OK;
}

// ---- event delivery --------------------------------------------------------

static const qstr znd_event_fields[4] = {
    MP_QSTR_source, MP_QSTR_kind, MP_QSTR_value, MP_QSTR_error,
};

static mp_obj_t make_record(mp_obj_t source, uint8_t kind, mp_obj_t value, int32_t error) {
    mp_obj_t items[4] = { source, MP_OBJ_NEW_SMALL_INT(kind), value,
                          MP_OBJ_NEW_SMALL_INT(error) };
    return mp_obj_new_attrtuple(znd_event_fields, 4, items);
}

static mp_obj_t build_result_tuple(const zn_mdns_browse_result_t *e) {
    mp_obj_t items[5];
    items[0] = mp_obj_new_str(e->instance, strlen(e->instance));
    items[1] = mp_obj_new_str(e->host, strlen(e->host));
    items[2] = MP_OBJ_NEW_SMALL_INT(e->port);
    if (e->has_a) {
        uint8_t octets[4];
        memcpy(octets, &e->address, 4);
        char ip[16];
        size_t n = 0;
        for (int o = 0; o < 4; o++) {
            char digits[4];
            int dn = 0;
            uint8_t v = octets[o];
            if (v >= 100) {
                digits[dn++] = (char)('0' + v / 100);
                v = (uint8_t)(v % 100);
            }
            if (dn > 0 || v >= 10) {
                digits[dn++] = (char)('0' + v / 10);
                v = (uint8_t)(v % 10);
            }
            digits[dn++] = (char)('0' + v);
            if (n + (size_t)dn + (o < 3 ? 1u : 0u) >= sizeof(ip)) {
                break;
            }
            memcpy(ip + n, digits, (size_t)dn);
            n += (size_t)dn;
            if (o < 3) {
                ip[n++] = '.';
            }
        }
        items[3] = mp_obj_new_str(ip, n);
    } else {
        items[3] = mp_const_none;
    }
    items[4] = mp_obj_new_bytes(e->txt, e->txt_len);
    return mp_obj_new_tuple(5, items);
}

static mp_obj_t build_value(const disc_event_t *ev) {
    switch (ev->value_kind) {
        case 2:
            return build_result_tuple(&ev->value.result);
        case 3:
            return mp_obj_new_int_from_uint(ev->value.count);
        case 1:
            return mp_obj_new_str(ev->value.name, strlen(ev->value.name));
        default:
            return mp_const_none;
    }
}

typedef struct {
    disc_event_t ev;
    mp_obj_t source;
} done_t;

// Staged batch state in BSS instead of a ~9.5 KiB core-0 stack frame. The
// MP_STATE_VM(znd_batch_roots) entries root every popped event's source until
// commit or rollback.
static done_t znd_done[ZO_SLOTS][ZND_EVENTS_MAX];
static uint32_t znd_done_n[ZO_SLOTS];
static bool znd_staged[ZO_SLOTS];

// Pops discovery events and appends their records to `list`, holding the
// popped queue reservations until commit. A raise requeues every event popped
// in this call before propagating.
void znd_append_events_stage(uint8_t slot, uint32_t generation, mp_obj_t list, uint32_t max) {
    if (slot >= ZO_SLOTS) {
        return;
    }
    znd_staged[slot] = false;
    znd_done_n[slot] = 0;
    if (max == 0) {
        uint32_t s = lock_state();
        bool pending = queue_has_locked(slot, generation);
        unlock_state(s);
        if (pending) {
            signal_owner(slot, generation);
        }
        return;
    }
    done_t *done = znd_done[slot];
    uint32_t done_n = 0;
    for (uint32_t i = 0; i < max && done_n < ZND_EVENTS_MAX; i++) {
        disc_event_t ev;
        mp_obj_t source = MP_OBJ_NULL;
        uint32_t s = lock_state();
        bool have = queue_pop_locked(slot, generation, &ev, &source);
        if (have) {
            done[done_n].ev = ev;
            done[done_n].source = source;
            MP_STATE_VM(znd_batch_roots)[slot * ZND_EVENTS_MAX + done_n] = source;
        }
        unlock_state(s);
        if (!have) {
            break;
        }
        nlr_buf_t nlr;
        if (nlr_push(&nlr) == 0) {
#ifdef ZND_TEST
            if (done_n == test_append_fail_at) {
                test_append_fail_at = 0xffffffffu;
                mp_raise_type(&mp_type_MemoryError);
            }
#endif
            mp_obj_t value = build_value(&ev);
            mp_obj_t record = make_record(source, ev.kind, value, ev.error);
            mp_obj_list_append(list, record);
            nlr_pop();
        } else {
            // Building raised after the pop: requeue the popped event and
            // every event appended earlier in this batch, in order, then
            // re-signal the owner.
            s = lock_state();
            (void)queue_requeue_front_locked(slot, &ev, source);
            stats.requeued++;
            for (uint32_t k = done_n; k > 0; k--) {
                (void)queue_requeue_front_locked(slot, &done[k - 1].ev, done[k - 1].source);
                stats.requeued++;
            }
            for (uint32_t k = 0; k <= done_n; k++) {
                MP_STATE_VM(znd_batch_roots)[slot * ZND_EVENTS_MAX + k] = MP_OBJ_NULL;
            }
            znd_staged[slot] = false;
            znd_done_n[slot] = 0;
            unlock_state(s);
            signal_owner(slot, generation);
            nlr_jump(nlr.ret_val);
        }
        done_n++;
    }
    uint32_t s = lock_state();
    znd_done_n[slot] = done_n;
    znd_staged[slot] = true;
    unlock_state(s);
}

void znd_append_events_commit(uint8_t slot, uint32_t generation) {
    if (slot >= ZO_SLOTS || !znd_staged[slot]) {
        return;
    }
    uint32_t done_n = znd_done_n[slot];
    uint32_t s = lock_state();
    if (queues[slot].reserved >= done_n) {
        queues[slot].reserved = (uint8_t)(queues[slot].reserved - done_n);
    } else {
        queues[slot].reserved = 0;
    }
    for (uint32_t k = 0; k < done_n; k++) {
        MP_STATE_VM(znd_batch_roots)[slot * ZND_EVENTS_MAX + k] = MP_OBJ_NULL;
    }
    bool pending = queue_has_locked(slot, generation);
    znd_staged[slot] = false;
    znd_done_n[slot] = 0;
    unlock_state(s);
    if (pending) {
        signal_owner(slot, generation);
    }
}

void znd_append_events_rollback(uint8_t slot, uint32_t generation) {
    if (slot >= ZO_SLOTS || !znd_staged[slot]) {
        return;
    }
    done_t *done = znd_done[slot];
    uint32_t done_n = znd_done_n[slot];
    uint32_t s = lock_state();
    for (uint32_t k = done_n; k > 0; k--) {
        (void)queue_requeue_front_locked(slot, &done[k - 1].ev, done[k - 1].source);
        stats.requeued++;
    }
    for (uint32_t k = 0; k < done_n; k++) {
        MP_STATE_VM(znd_batch_roots)[slot * ZND_EVENTS_MAX + k] = MP_OBJ_NULL;
    }
    znd_staged[slot] = false;
    znd_done_n[slot] = 0;
    unlock_state(s);
    signal_owner(slot, generation);
}

mp_obj_t znd_append_events(uint8_t slot, uint32_t generation, mp_obj_t list, uint32_t max) {
    znd_append_events_stage(slot, generation, list, max);
    znd_append_events_commit(slot, generation);
    return list;
}
