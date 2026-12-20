// SPDX-License-Identifier: Apache-2.0
//
// The `znet` base module (task N14). modznet.h describes the guest API, the
// records and the caller duties.
//
// The binding reuses the port functions of the IPC binding: zi_port_bound()
// names the calling instance and zi_port_roots() its operation callback
// roots, so the runtime needs no new port function. ZNB_HANDLE_OBJ(handle)
// builds the handle int; the unix test build replaces it to inject a
// failure.
//
// Locking. The owner records and the published state are guarded by
// zno_port_lock(), the short lock of zeniba_net_ops. It is never held while
// zeniba_net_ops or zeniba_ops is called or while anything allocates.

#include <string.h>

#include "py/runtime.h"

#include "modznet.h"
#include "zeniba_ipc_py.h"
#include "zeniba_net_ops.h"
#include "zeniba_ops.h"

// The unix test build names a header that replaces ZNB_HANDLE_OBJ.
#ifdef ZNB_TEST_HEADER
#include ZNB_TEST_HEADER
#endif

#ifndef ZNB_HANDLE_OBJ
#define ZNB_HANDLE_OBJ(handle) mp_obj_new_int_from_uint(handle)
#endif

// The radio control entries (task N52) are part of the module only when the
// image builds with -DZNET_WITH_RADIO; znet_radio.h has the list.
#ifdef ZNET_WITH_RADIO
#include "znet_radio.h"
#define ZNET_RADIO_ENTRIES ZNR_MODULE_ENTRIES
#else
#define ZNET_RADIO_ENTRIES
#endif

// The WLAN aliases (task N59) need the radio binding; znet_wlan.h has the list.
#ifdef ZNET_WITH_WLAN
#ifndef ZNET_WITH_RADIO
#error "ZNET_WITH_WLAN needs ZNET_WITH_RADIO"
#endif
#include "znet_wlan.h"
#define ZNET_WLAN_ENTRIES ZNW_MODULE_ENTRIES
#else
#define ZNET_WLAN_ENTRIES
#endif

// The HTTP client entries (task N64) are part of the module only when the
// image builds with -DZNET_WITH_HTTP; znet_http_client.h has the list.
#ifdef ZNET_WITH_HTTP
#include "znet_http_client.h"
#define ZNET_HTTP_ENTRIES ZNH_MODULE_ENTRIES
#else
#define ZNET_HTTP_ENTRIES
#endif

// The HTTP server entries (task N68) are part of the module only when the
// image builds with -DZNET_WITH_HTTP_SERVER; znet_http_server.h has the list.
#ifdef ZNET_WITH_HTTP_SERVER
#include "py/objtuple.h"
#include "znet_http_server.h"
#define ZNET_HTTP_SERVER_MODULE_ENTRIES ZNET_HTTP_SERVER_ENTRIES
#else
#define ZNET_HTTP_SERVER_MODULE_ENTRIES
#endif

// The discovery entries (task N76) need the HTTP server binding.
#ifdef ZNET_WITH_DISCOVERY
#ifndef ZNET_WITH_HTTP_SERVER
#error "ZNET_WITH_DISCOVERY needs ZNET_WITH_HTTP_SERVER"
#endif
#include "znet_discovery.h"
#define ZNET_DISCOVERY_MODULE_ENTRIES ZNET_DISCOVERY_ENTRIES
#define ZNET_DISCOVERY_HOOK(snapshot) znd_link_published(snapshot)
#else
#define ZNET_DISCOVERY_MODULE_ENTRIES
#define ZNET_DISCOVERY_HOOK(snapshot) ((void)0)
#endif

// The WebSocket server entries (task N72) need the HTTP server binding, since
// an upgrade moves its live peer slot into WebSocket mode.
#ifdef ZNET_WITH_WS
#ifndef ZNET_WITH_HTTP_SERVER
#error "ZNET_WITH_WS needs ZNET_WITH_HTTP_SERVER"
#endif
#include "znet_ws.h"
#define ZNET_WS_MODULE_ENTRIES ZNET_WS_ENTRIES
#else
#define ZNET_WS_MODULE_ENTRIES
#endif

// The optional portal entries (task N78) need both flags.
#ifdef ZNET_WITH_PORTAL
#ifndef ZNET_WITH_HTTP_SERVER
#error "ZNET_WITH_PORTAL needs ZNET_WITH_HTTP_SERVER"
#endif
#include "znet_portal.h"
#define ZNET_PORTAL_HOOK(snapshot) znpt_link_published(snapshot)
#else
#define ZNET_PORTAL_HOOK(snapshot) ((void)0)
#endif

// The unix test build runs a publish here to force the race with watch().
#ifndef ZNB_BEFORE_WATCH
#define ZNB_BEFORE_WATCH() ((void)0)
#endif

typedef struct {
    uint32_t generation; // owner of the record; 0 if none
    uint32_t seen;       // publish count of the last snapshot taken; 0 if none
} owner_t;

static owner_t owners[ZO_SLOTS];
static uint32_t published; // publish count; 0 while nothing is published
static zn_link_snapshot_t link_state;
static zn_status_t link_error;
static znb_stats_t stats;

void znb_reset(void) {
    uint32_t s = zno_port_lock();
    memset(owners, 0, sizeof(owners));
    published = 0;
    memset(&link_state, 0, sizeof(link_state));
    link_error = ZN_STATUS_OK;
    memset(&stats, 0, sizeof(stats));
    zno_port_unlock(s);
}

bool znb_last(zn_link_snapshot_t *out) {
    uint32_t s = zno_port_lock();
    bool have = published != 0;
    if (have) {
        *out = link_state;
    }
    zno_port_unlock(s);
    return have;
}

znb_stats_t znb_stats(void) {
    uint32_t s = zno_port_lock();
    znb_stats_t copy = stats;
    zno_port_unlock(s);
    return copy;
}

static void count_signal(void) {
    uint32_t s = zno_port_lock();
    stats.signals++;
    zno_port_unlock(s);
}

void znb_publish(const zn_link_snapshot_t *snapshot, zn_status_t error) {
    uint32_t gens[ZO_SLOTS];
    uint32_t s = zno_port_lock();
    link_state = *snapshot;
    link_error = error;
    // Never 0, which means nothing published.
    published = published + 1u == 0 ? 1u : published + 1u;
    stats.publishes++;
    for (uint8_t i = 0; i < ZO_SLOTS; ++i) {
        gens[i] = owners[i].generation;
    }
    zno_port_unlock(s);
    // Outside the lock: zno_watching() and zo_signal() take their own. A
    // signal that races a take only produces an empty batch.
    ZNET_DISCOVERY_HOOK(snapshot);
    ZNET_PORTAL_HOOK(snapshot);
    for (uint8_t i = 0; i < ZO_SLOTS; ++i) {
        uint32_t h;
        if (gens[i] != 0 && zno_watching(i, gens[i], &h)) {
            (void)zo_signal(h);
            count_signal();
        }
    }
}

static void raise_status(zn_status_t rc) {
    if (rc == ZN_STATUS_CLOSED) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("operations closed"));
    }
    if (rc == ZN_STATUS_BUSY) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("already watching"));
    }
    if (rc == ZN_STATUS_NO_SPACE) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("too many operations"));
    }
    mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("watch failed"));
}

// Undoes a reservation or a watch: unwatch first, then close, then the root.
static void drop_watch(uint8_t slot, uint32_t generation, uint32_t handle) {
    (void)zno_unwatch(slot, generation, handle);
    zo_close(handle, slot, generation);
    zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)] = MP_OBJ_NULL;
}

static mp_obj_t znet_watch(mp_obj_t callback) {
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    if (!mp_obj_is_callable(callback)) {
        mp_raise_TypeError(MP_ERROR_TEXT("callback must be callable"));
    }
    uint32_t handle;
    zn_status_t rc = zno_reserve_watch(slot, generation, &handle);
    if (rc != ZN_STATUS_OK) {
        raise_status(rc);
    }
    mp_obj_t obj = MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        obj = ZNB_HANDLE_OBJ(handle);
        nlr_pop();
    } else {
        drop_watch(slot, generation, handle);
        nlr_jump(nlr.ret_val);
    }
    zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)] = callback;
    // The owner record before the watch goes live, so a publish that sees
    // the live watch also finds the record.
    uint32_t s = zno_port_lock();
    owners[slot].generation = generation;
    owners[slot].seen = 0;
    zno_port_unlock(s);
    ZNB_BEFORE_WATCH();
    rc = zno_watch(slot, generation, handle);
    if (rc != ZN_STATUS_OK) {
        // The handle died between the reservation and here, for example a
        // cancel from another path.
        drop_watch(slot, generation, handle);
        raise_status(rc);
    }
    // Read only now that the watch is live. A publish before this point
    // found no live watch and did not signal; one after it signals itself.
    // Either way one of the two signals, and a duplicate merges.
    s = zno_port_lock();
    bool available = published != 0;
    zno_port_unlock(s);
    if (available) {
        (void)zo_signal(handle);
        count_signal();
    }
    return obj;
}
static MP_DEFINE_CONST_FUN_OBJ_1(znet_watch_obj, znet_watch);

static mp_obj_t znet_unwatch(void) {
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    uint32_t handle;
    if (!zno_watching(slot, generation, &handle)) {
        return mp_const_false;
    }
    drop_watch(slot, generation, handle);
    uint32_t s = zno_port_lock();
    if (owners[slot].generation == generation) {
        owners[slot].generation = 0;
        owners[slot].seen = 0;
    }
    zno_port_unlock(s);
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(znet_unwatch_obj, znet_unwatch);

typedef struct {
    bool link;
    uint8_t kind;
    uint32_t previous; // owner's seen before this take
    uint32_t count;    // publish count taken
    zn_link_snapshot_t state;
    zn_status_t error;
    uint32_t n;
    zno_event_t events[ZNB_EVENTS_MAX];
} batch_t;

static mp_obj_t tuple3(mp_obj_t a, mp_obj_t b, mp_obj_t c) {
    mp_obj_t items[3] = {a, b, c};
    return mp_obj_new_tuple(3, items);
}

static mp_obj_t record(mp_int_t source, mp_int_t kind, mp_obj_t value, mp_int_t error) {
    mp_obj_t items[4] = {MP_OBJ_NEW_SMALL_INT(source), MP_OBJ_NEW_SMALL_INT(kind), value,
                         MP_OBJ_NEW_SMALL_INT(error)};
#ifdef ZNET_WITH_HTTP_SERVER
    static const qstr fields[4] = {MP_QSTR_source, MP_QSTR_kind, MP_QSTR_value, MP_QSTR_error};
    return mp_obj_new_attrtuple(fields, 4, items);
#else
    return mp_obj_new_tuple(4, items);
#endif
}

static mp_obj_t build(const batch_t *b) {
    mp_obj_t list = mp_obj_new_list(0, NULL);
    if (b->link) {
        mp_obj_t v[5] = {
            MP_OBJ_NEW_SMALL_INT(b->state.mode), MP_OBJ_NEW_SMALL_INT(b->state.phase),
            MP_OBJ_NEW_SMALL_INT(b->state.cause), mp_obj_new_int_from_uint(b->state.interface_epoch),
            mp_obj_new_int_from_uint(b->state.sequence),
        };
        mp_obj_list_append(list, record(ZNB_SOURCE_LINK, b->kind, mp_obj_new_tuple(5, v), b->error));
    }
    for (uint32_t i = 0; i < b->n; ++i) {
        const zno_event_t *e = &b->events[i];
        mp_obj_t v = tuple3(MP_OBJ_NEW_SMALL_INT(e->identity.index), mp_obj_new_int_from_uint(e->identity.sequence),
            mp_obj_new_int_from_uint(e->bits));
        mp_obj_list_append(list, record(ZNB_SOURCE_RESOURCE, ZNB_KIND_READY, v, 0));
    }
    return list;
}

// Puts a take back after building its batch raised.
static void restore(uint8_t slot, uint32_t generation, const batch_t *b) {
    uint32_t s = zno_port_lock();
    if (b->link && owners[slot].generation == generation && owners[slot].seen == b->count) {
        owners[slot].seen = b->previous;
    }
    stats.restored++;
    zno_port_unlock(s);
    for (uint32_t i = 0; i < b->n; ++i) {
        // STALE if the resource closed meanwhile: then its bits are moot.
        (void)zno_ready(&b->events[i].identity, b->events[i].bits);
    }
    if (b->link) {
        uint32_t h;
        if (zno_watching(slot, generation, &h)) {
            (void)zo_signal(h);
            count_signal();
        }
    }
}

static mp_obj_t znet_events(size_t n_args, const mp_obj_t *args) {
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    uint32_t handle = (uint32_t)mp_obj_get_int_truncated(args[0]);
    mp_int_t limit = n_args > 1 ? mp_obj_get_int(args[1]) : (mp_int_t)ZNB_EVENTS_DEFAULT;
    if (limit < 1 || limit > (mp_int_t)ZNB_EVENTS_MAX) {
        mp_raise_ValueError(MP_ERROR_TEXT("limit 1..8"));
    }
    uint32_t watched;
    if (!zno_watching(slot, generation, &watched)) {
        // Cancelled, stopped or never watched: nothing to deliver.
        return mp_obj_new_list(0, NULL);
    }
    if (watched != handle) {
        mp_raise_ValueError(MP_ERROR_TEXT("not this instance's watch"));
    }
    if (!zo_live(handle, slot, generation)) {
        // The instance closed the handle itself (_zeniba.cancel), which runs
        // no cancel hook: drop the dead watch now.
        (void)zno_unwatch(slot, generation, handle);
        return mp_obj_new_list(0, NULL);
    }
    batch_t b;
    memset(&b, 0, sizeof(b));
    uint32_t room = (uint32_t)limit;
    uint32_t s = zno_port_lock();
    owner_t *o = &owners[slot];
    if (o->generation == generation && published != 0 && o->seen != published) {
        b.link = true;
        b.kind = o->seen == 0 ? ZNB_KIND_INITIAL : ZNB_KIND_CHANGE;
        b.previous = o->seen;
        b.count = published;
        b.state = link_state;
        b.error = link_error;
        o->seen = published;
        stats.snapshots++;
        room--;
    }
    zno_port_unlock(s);
    // Always called, also with no room: it is the acknowledgement, and it
    // signals again if bits remain.
    b.n = zno_take(slot, generation, b.events, room);
    mp_obj_t list = MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        list = build(&b);
#ifdef ZNET_WITH_HTTP_SERVER
        uint32_t used = (b.link ? 1u : 0u) + b.n;
#if defined(ZNET_WITH_WS)
        uint32_t room = used < (uint32_t)limit ? (uint32_t)limit - used : 0u;
        znht_append_events_stage(slot, generation, list, room);
        (void)znws_append_events_stage(slot, generation, list, (uint32_t)limit);
#elif defined(ZNET_WITH_DISCOVERY)
        znht_append_events_stage(slot, generation, list,
            used < (uint32_t)limit ? (uint32_t)limit - used : 0u);
#else
        (void)znht_append_events(slot, generation, list, used < (uint32_t)limit ? (uint32_t)limit - used : 0u);
#endif
#ifdef ZNET_WITH_DISCOVERY
        size_t have = 0;
        mp_obj_t *list_items = NULL;
        mp_obj_list_get(list, &have, &list_items);
        znd_append_events_stage(slot, generation, list,
            have < (size_t)limit ? (uint32_t)((size_t)limit - have) : 0u);
#endif
#if defined(ZNET_WITH_WS)
        znht_append_events_commit(slot, generation);
        znws_append_events_commit(slot, generation);
#elif defined(ZNET_WITH_DISCOVERY)
        znht_append_events_commit(slot, generation);
#endif
#ifdef ZNET_WITH_DISCOVERY
        znd_append_events_commit(slot, generation);
#endif
#endif
        nlr_pop();
    } else {
#ifdef ZNET_WITH_HTTP_SERVER
#ifdef ZNET_WITH_DISCOVERY
        znd_append_events_rollback(slot, generation);
#endif
#ifdef ZNET_WITH_WS
        znws_append_events_rollback(slot, generation);
#endif
        znht_append_events_rollback(slot, generation);
#endif
        restore(slot, generation, &b);
        nlr_jump(nlr.ret_val);
    }
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(znet_events_obj, 1, 2, znet_events);

static const mp_rom_map_elem_t znet_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR_znet) },
    { MP_ROM_QSTR(MP_QSTR_watch), MP_ROM_PTR(&znet_watch_obj) },
    { MP_ROM_QSTR(MP_QSTR_unwatch), MP_ROM_PTR(&znet_unwatch_obj) },
    { MP_ROM_QSTR(MP_QSTR_events), MP_ROM_PTR(&znet_events_obj) },
    { MP_ROM_QSTR(MP_QSTR_EVENTS_MAX), MP_ROM_INT(ZNB_EVENTS_MAX) },
    { MP_ROM_QSTR(MP_QSTR_SOURCE_LINK), MP_ROM_INT(ZNB_SOURCE_LINK) },
    { MP_ROM_QSTR(MP_QSTR_SOURCE_RESOURCE), MP_ROM_INT(ZNB_SOURCE_RESOURCE) },
    { MP_ROM_QSTR(MP_QSTR_KIND_INITIAL), MP_ROM_INT(ZNB_KIND_INITIAL) },
    { MP_ROM_QSTR(MP_QSTR_KIND_CHANGE), MP_ROM_INT(ZNB_KIND_CHANGE) },
    { MP_ROM_QSTR(MP_QSTR_KIND_READY), MP_ROM_INT(ZNB_KIND_READY) },
    { MP_ROM_QSTR(MP_QSTR_PHASE_DOWN), MP_ROM_INT(ZN_LINK_PHASE_DOWN) },
    { MP_ROM_QSTR(MP_QSTR_PHASE_STARTING), MP_ROM_INT(ZN_LINK_PHASE_STARTING) },
    { MP_ROM_QSTR(MP_QSTR_PHASE_UP), MP_ROM_INT(ZN_LINK_PHASE_UP) },
    { MP_ROM_QSTR(MP_QSTR_PHASE_LOST), MP_ROM_INT(ZN_LINK_PHASE_LOST) },
    { MP_ROM_QSTR(MP_QSTR_PHASE_FAILED), MP_ROM_INT(ZN_LINK_PHASE_FAILED) },
    { MP_ROM_QSTR(MP_QSTR_PHASE_STOPPING), MP_ROM_INT(ZN_LINK_PHASE_STOPPING) },
    ZNET_RADIO_ENTRIES
    ZNET_WLAN_ENTRIES
    ZNET_HTTP_ENTRIES
    ZNET_HTTP_SERVER_MODULE_ENTRIES
    ZNET_DISCOVERY_MODULE_ENTRIES
    ZNET_WS_MODULE_ENTRIES
};
static MP_DEFINE_CONST_DICT(znet_globals, znet_globals_table);

const mp_obj_module_t znet_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&znet_globals,
};

MP_REGISTER_MODULE(MP_QSTR_znet, znet_module);
