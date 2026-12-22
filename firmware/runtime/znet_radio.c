// SPDX-License-Identifier: Apache-2.0
//
// The radio control binding of `znet` (task N52). znet_radio.h describes the
// guest API, the service it needs and the caller duties.

#include <string.h>

#include "py/mperrno.h"
#include "py/objstr.h"
#include "py/runtime.h"

#include "modznet.h"
#include "zeniba_ipc_py.h"
#include "zeniba_net_ops.h"
#include "znet_radio.h"

#ifdef ZNR_TEST_HEADER
#include ZNR_TEST_HEADER
#endif

// The unix test build replaces this to fail the allocation of the object
// after the service granted the claim.
#ifndef ZNR_BEFORE_OBJECT
#define ZNR_BEFORE_OBJECT() ((void)0)
#endif

// The unix test build records each published snapshot here.
#ifndef ZNR_PUBLISH_TAP
#define ZNR_PUBLISH_TAP(snapshot, error) ((void)0)
#endif

static const znr_service_t *service;
static void *service_ctx;
static zn_link_snapshot_t latest;
static znr_stats_t stats;

void znr_bind(const znr_service_t *svc, void *ctx) {
    service = svc;
    service_ctx = ctx;
}

static void count(uint32_t *field) {
    uint32_t s = zno_port_lock();
    (*field)++;
    zno_port_unlock(s);
}

static void wipe(void *p, size_t n) {
    volatile uint8_t *v = p;
    for (size_t i = 0; i < n; ++i) {
        v[i] = 0;
    }
}

static void wipe_target(znr_target_t *t, bool counted) {
    uint32_t key_len = t->has_key ? t->key_len : 0;
    wipe(t, sizeof(*t));
    if (counted && key_len != 0) {
        // Counted only if the key bytes are really gone.
        uint8_t seen = 0;
        for (size_t i = 0; i < sizeof(t->key); ++i) {
            seen |= t->key[i];
        }
        if (seen == 0) {
            uint32_t s = zno_port_lock();
            stats.wiped += key_len;
            zno_port_unlock(s);
        }
    }
}

void znr_publish_link(const zn_link_snapshot_t *snapshot, zn_status_t error) {
    uint32_t s = zno_port_lock();
    latest = *snapshot;
    stats.publishes++;
    zno_port_unlock(s);
    ZNR_PUBLISH_TAP(snapshot, error);
    znb_publish(snapshot, error);
}

void znr_request_reboot(void) {
    count(&stats.reboots);
    znr_port_reboot();
}

int znr_holder(znr_grant_t *out) {
    return service != NULL ? service->holder(service_ctx, out) : 0;
}

const znr_service_t *znr_service(void **ctx) {
    if (ctx != NULL) {
        *ctx = service_ctx;
    }
    return service;
}

void znr_link(zn_link_snapshot_t *out) {
    uint32_t s = zno_port_lock();
    *out = latest;
    zno_port_unlock(s);
}

void znr_owner_stopped(uint8_t slot, uint32_t generation) {
    count(&stats.owner_stops);
    if (service != NULL) {
        service->owner_stopped(service_ctx, slot, generation);
    }
}

void znr_force_stop(uint8_t cause) {
    count(&stats.force_stops);
    if (service != NULL) {
        service->force_stop(service_ctx, cause);
    }
}

void znr_reset(void) {
    uint32_t s = zno_port_lock();
    memset(&latest, 0, sizeof(latest));
    memset(&stats, 0, sizeof(stats));
    stats.resets = 1;
    zno_port_unlock(s);
    if (service != NULL) {
        service->reset(service_ctx);
    }
}

znr_stats_t znr_stats(void) {
    uint32_t s = zno_port_lock();
    znr_stats_t copy = stats;
    zno_port_unlock(s);
    return copy;
}

// ---- errors ----------------------------------------------------------------

static const znr_service_t *need_service(void) {
    if (service == NULL) {
        mp_raise_OSError(MP_ENODEV);
    }
    return service;
}

static void raise_rc(int rc) {
    switch (rc) {
        case ZNR_E_BUSY:
            mp_raise_OSError(MP_EBUSY);
        case ZNR_E_PERM:
            mp_raise_OSError(MP_EPERM);
        case ZNR_E_NOMEM:
            mp_raise_OSError(MP_ENOMEM);
        case ZNR_E_NOTSUP:
            mp_raise_OSError(MP_EOPNOTSUPP);
        default:
            mp_raise_OSError(MP_EINVAL);
    }
}

// ---- info and capabilities ---------------------------------------------------

static mp_obj_t opt_bytes(bool valid, const uint8_t *p, size_t n) {
    return valid ? mp_obj_new_bytes(p, n) : mp_const_none;
}

static mp_obj_t opt_int(bool valid, mp_int_t v) {
    return valid ? MP_OBJ_NEW_SMALL_INT(v) : mp_const_none;
}

static void store(mp_obj_t d, qstr key, mp_obj_t v) {
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(key), v);
}

static mp_obj_t znr_info(void) {
    zn_link_snapshot_t s;
    uint32_t lock = zno_port_lock();
    s = latest;
    zno_port_unlock(lock);
    uint32_t v = s.valid;
    mp_obj_t d = mp_obj_new_dict(16);
    store(d, MP_QSTR_mode, MP_OBJ_NEW_SMALL_INT(s.mode));
    store(d, MP_QSTR_phase, MP_OBJ_NEW_SMALL_INT(s.phase));
    store(d, MP_QSTR_cause, MP_OBJ_NEW_SMALL_INT(s.cause));
    store(d, MP_QSTR_epoch, mp_obj_new_int_from_uint(s.interface_epoch));
    store(d, MP_QSTR_sequence, mp_obj_new_int_from_uint(s.sequence));
    store(d, MP_QSTR_dhcp, MP_OBJ_NEW_SMALL_INT(s.dhcp));
    store(d, MP_QSTR_mac, opt_bytes(v & ZN_LINK_HAS_MAC, s.mac, 6));
    store(d, MP_QSTR_ssid, opt_bytes(v & ZN_LINK_HAS_SSID, s.ssid, s.ssid_length > 32 ? 32 : s.ssid_length));
    store(d, MP_QSTR_bssid, opt_bytes(v & ZN_LINK_HAS_BSSID, s.bssid, 6));
    store(d, MP_QSTR_channel, opt_int(v & ZN_LINK_HAS_CHANNEL, s.channel));
    store(d, MP_QSTR_rssi, opt_int(v & ZN_LINK_HAS_RSSI, s.rssi));
    store(d, MP_QSTR_address, opt_bytes(v & ZN_LINK_HAS_ADDRESS, s.address, 4));
    store(d, MP_QSTR_netmask, opt_bytes(v & ZN_LINK_HAS_ADDRESS, s.netmask, 4));
    store(d, MP_QSTR_gateway, opt_bytes(v & ZN_LINK_HAS_GATEWAY, s.gateway, 4));
    store(d, MP_QSTR_dns, opt_bytes(v & ZN_LINK_HAS_DNS, s.dns, 4));
    store(d, MP_QSTR_power_save, opt_int(v & ZN_LINK_HAS_POWER_SAVE, s.power_save));
    return d;
}
MP_DEFINE_CONST_FUN_OBJ_0(znr_info_obj, znr_info);

typedef struct {
    qstr name;
    uint8_t offset;
    uint8_t size;
} limit_field_t;

#define LIM32(n) { MP_QSTR_##n, offsetof(zn_limits_t, n), 4 }
#define LIM16(n) { MP_QSTR_##n, offsetof(zn_limits_t, n), 2 }
static const limit_field_t limit_fields[] = {
    LIM32(stream_rx_bytes), LIM32(stream_tx_bytes), LIM32(peer_scratch_bytes), LIM32(datagram_bytes),
    LIM32(lwip_heap_bytes), LIM32(ws_message_bytes), LIM32(http_head_bytes), LIM32(http_target_bytes),
    LIM32(http_body_bytes), LIM32(http_reply_bytes), LIM32(http_head_ms), LIM32(http_idle_ms),
    LIM32(http_write_ms), LIM32(http_request_ms), LIM32(http_keepalive_ms), LIM32(ws_close_ms),
    LIM16(tcp_pcbs), LIM16(tcp_listeners), LIM16(tcp_pending), LIM16(tcp_peers), LIM16(tcp_transient),
    LIM16(udp_pcbs), LIM16(udp_guest), LIM16(udp_queued), LIM16(ws_queued), LIM16(dns_lookups),
    LIM16(http_fields), LIM16(http_keepalive_requests),
};

static mp_obj_t limits_dict(const zn_limits_t *l) {
    mp_obj_t d = mp_obj_new_dict(MP_ARRAY_SIZE(limit_fields));
    for (size_t i = 0; i < MP_ARRAY_SIZE(limit_fields); ++i) {
        const uint8_t *p = (const uint8_t *)l + limit_fields[i].offset;
        uint32_t x;
        if (limit_fields[i].size == 4) {
            uint32_t w;
            memcpy(&w, p, 4);
            x = w;
        } else {
            uint16_t w;
            memcpy(&w, p, 2);
            x = w;
        }
        store(d, limit_fields[i].name, mp_obj_new_int_from_uint(x));
    }
    return d;
}

static mp_obj_t znr_capabilities(void) {
    const znr_service_t *svc = need_service();
    znr_caps_t c;
    memset(&c, 0, sizeof(c));
    svc->capabilities(service_ctx, &c);
    mp_obj_t d = mp_obj_new_dict(12);
    store(d, MP_QSTR_abi, MP_OBJ_NEW_SMALL_INT(ZN_ABI_VERSION));
    store(d, MP_QSTR_station, mp_obj_new_bool(c.flags & ZNR_CAP_STATION));
    store(d, MP_QSTR_hotspot_open, mp_obj_new_bool(c.flags & ZNR_CAP_HOTSPOT_OPEN));
    store(d, MP_QSTR_hotspot_protected, mp_obj_new_bool(c.flags & ZNR_CAP_HOTSPOT_PROTECTED));
    store(d, MP_QSTR_client_list, mp_obj_new_bool(c.flags & ZNR_CAP_CLIENT_LIST));
    store(d, MP_QSTR_max_clients, MP_OBJ_NEW_SMALL_INT(c.max_clients));
    mp_obj_t ch[2] = {MP_OBJ_NEW_SMALL_INT(c.channel_min), MP_OBJ_NEW_SMALL_INT(c.channel_max)};
    store(d, MP_QSTR_channels, mp_obj_new_tuple(2, ch));
    store(d, MP_QSTR_country, c.country[0] != 0 ? mp_obj_new_str((const char *)c.country, 2) : mp_const_none);
    store(d, MP_QSTR_power_modes, MP_OBJ_NEW_SMALL_INT(c.power_modes));
    store(d, MP_QSTR_ssid_max, MP_OBJ_NEW_SMALL_INT(ZNR_SSID_MAX));
    store(d, MP_QSTR_key_range, mp_obj_new_tuple(2, (mp_obj_t[]){MP_OBJ_NEW_SMALL_INT(ZNR_KEY_MIN), MP_OBJ_NEW_SMALL_INT(ZNR_KEY_MAX)}));
    store(d, MP_QSTR_limits, limits_dict(&c.compiled));
    store(d, MP_QSTR_measured, c.measured_valid ? limits_dict(&c.measured) : mp_const_none);
    return d;
}
MP_DEFINE_CONST_FUN_OBJ_0(znr_capabilities_obj, znr_capabilities);

// ---- the Radio object -----------------------------------------------------------

typedef struct {
    mp_obj_base_t base;
    znr_grant_t grant;
} radio_t;

static mp_obj_t znr_claim_radio(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    static const mp_arg_t allowed[] = {
        { MP_QSTR_takeover, MP_ARG_BOOL, { .u_bool = false } },
    };
    mp_arg_val_t a[1];
    mp_arg_parse_all(n_args, pos_args, kw_args, MP_ARRAY_SIZE(allowed), allowed, a);
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    const znr_service_t *svc = need_service();
    #if ZNR_HOTSPOT_ONLY
    if (!znr_port_may_claim(slot)) {
        mp_raise_OSError(MP_EPERM);
    }
    #endif
    znr_grant_t grant;
    memset(&grant, 0, sizeof(grant));
    int fresh = 0;
    int rc = svc->claim(service_ctx, slot, generation, a[0].u_bool, &grant, &fresh);
    if (rc != ZNR_OK) {
        raise_rc(rc);
    }
    if (fresh) {
        count(&stats.claims);
    }
    radio_t *r = NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        ZNR_BEFORE_OBJECT();
        r = mp_obj_malloc(radio_t, &znr_radio_type);
        nlr_pop();
    } else {
        // Give a grant created by this call back; it changed nothing.
        if (fresh) {
            (void)svc->release(service_ctx, &grant);
            count(&stats.claim_rollbacks);
        }
        nlr_jump(nlr.ret_val);
    }
    r->grant = grant;
    return MP_OBJ_FROM_PTR(r);
}
MP_DEFINE_CONST_FUN_OBJ_KW(znr_claim_radio_obj, 0, znr_claim_radio);

// The caller must be the instance that holds the object.
static radio_t *holder_self(mp_obj_t self_in, const znr_service_t **svc) {
    radio_t *self = MP_OBJ_TO_PTR(self_in);
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    if (self->grant.slot != slot || self->grant.generation != generation) {
        mp_raise_OSError(MP_EPERM);
    }
    *svc = need_service();
    return self;
}

static void text_arg(mp_obj_t o, const uint8_t **p, size_t *len) {
    if (!mp_obj_is_str_or_bytes(o)) {
        mp_raise_TypeError(MP_ERROR_TEXT("str or bytes expected"));
    }
    GET_STR_DATA_LEN(o, data, n);
    *p = data;
    *len = n;
}

static void set_ssid(znr_target_t *t, mp_obj_t o) {
    const uint8_t *p;
    size_t n;
    text_arg(o, &p, &n);
    if (n == 0 || n > ZNR_SSID_MAX) {
        mp_raise_ValueError(MP_ERROR_TEXT("ssid 1..32 bytes"));
    }
    memcpy(t->ssid, p, n);
    t->ssid_len = (uint8_t)n;
    t->has_ssid = 1;
}

// A key must be 8..63 printable ASCII bytes. Omitted means open; an explicit
// empty or invalid key is never downgraded to open.
static void set_key(znr_target_t *t, mp_obj_t o) {
    if (o == mp_const_none) {
        return;
    }
    const uint8_t *p;
    size_t n;
    text_arg(o, &p, &n);
    if (n < ZNR_KEY_MIN || n > ZNR_KEY_MAX) {
        mp_raise_ValueError(MP_ERROR_TEXT("key 8..63 characters"));
    }
    for (size_t i = 0; i < n; ++i) {
        if (p[i] < 0x20 || p[i] > 0x7E) {
            mp_raise_ValueError(MP_ERROR_TEXT("key not printable ASCII"));
        }
    }
    memcpy(t->key, p, n);
    t->key_len = (uint8_t)n;
    t->has_key = 1;
}

static void set_channel(znr_target_t *t, mp_obj_t o) {
    if (o == mp_const_none) {
        return;
    }
    mp_int_t c = mp_obj_get_int(o);
    if (c < 1 || c > 14) {
        mp_raise_ValueError(MP_ERROR_TEXT("channel 1..14"));
    }
    t->channel = (uint8_t)c;
}

#if !ZNR_HOTSPOT_ONLY
static void set_bssid(znr_target_t *t, mp_obj_t o) {
    if (o == mp_const_none) {
        return;
    }
    const uint8_t *p;
    size_t n;
    text_arg(o, &p, &n);
    if (!mp_obj_is_type(o, &mp_type_bytes) || n != 6) {
        mp_raise_ValueError(MP_ERROR_TEXT("bssid 6 bytes"));
    }
    memcpy(t->bssid, p, 6);
    t->has_bssid = 1;
}
#endif

static mp_obj_t send_target(radio_t *self, const znr_service_t *svc, znr_target_t *t) {
    count(&stats.switches);
    int rc = svc->switch_to(service_ctx, &self->grant, t);
    wipe_target(t, true);
    if (rc != ZNR_OK) {
        count(&stats.refused);
        raise_rc(rc);
    }
    return mp_const_none;
}

// The target is built on the stack; an exception while parsing wipes it.
#define TARGET_BEGIN(t, kind_) \
    znr_target_t t; \
    memset(&t, 0, sizeof(t)); \
    t.kind = kind_; \
    nlr_buf_t nlr_; \
    if (nlr_push(&nlr_) != 0) { \
        wipe_target(&t, false); \
        nlr_jump(nlr_.ret_val); \
    }
#define TARGET_END() nlr_pop()

static mp_obj_t radio_hotspot(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    static const mp_arg_t allowed[] = {
        { MP_QSTR_ssid, MP_ARG_REQUIRED | MP_ARG_OBJ, { .u_obj = MP_OBJ_NULL } },
        { MP_QSTR_key, MP_ARG_OBJ, { .u_obj = mp_const_none } },
        { MP_QSTR_channel, MP_ARG_OBJ, { .u_obj = mp_const_none } },
    };
    mp_arg_val_t a[3];
    mp_arg_parse_all(n_args - 1, pos_args + 1, kw_args, 3, allowed, a);
    const znr_service_t *svc;
    radio_t *self = holder_self(pos_args[0], &svc);
    #if ZNR_HOTSPOT_ONLY
    #if !ZENIBA_AP_UNLOCKED
    static const char locked[] = "this image cannot start an access point";
    mp_obj_t why[2] = {MP_OBJ_NEW_SMALL_INT(MP_EOPNOTSUPP), mp_obj_new_str(locked, sizeof locked - 1)};
    nlr_raise(mp_obj_new_exception_args(&mp_type_OSError, 2, why));
    #endif
    if (a[1].u_obj == mp_const_none) {
        mp_raise_ValueError(MP_ERROR_TEXT("key required"));
    }
    #endif
    TARGET_BEGIN(t, ZNR_TARGET_HOTSPOT);
    set_ssid(&t, a[0].u_obj);
    set_key(&t, a[1].u_obj);
    set_channel(&t, a[2].u_obj);
    TARGET_END();
    return send_target(self, svc, &t);
}
static MP_DEFINE_CONST_FUN_OBJ_KW(radio_hotspot_obj, 2, radio_hotspot);

#if !ZNR_HOTSPOT_ONLY
static mp_obj_t radio_connect(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    static const mp_arg_t allowed[] = {
        { MP_QSTR_ssid, MP_ARG_OBJ, { .u_obj = mp_const_none } },
        { MP_QSTR_key, MP_ARG_OBJ, { .u_obj = mp_const_none } },
        { MP_QSTR_bssid, MP_ARG_OBJ, { .u_obj = mp_const_none } },
        { MP_QSTR_channel, MP_ARG_OBJ, { .u_obj = mp_const_none } },
    };
    mp_arg_val_t a[4];
    mp_arg_parse_all(n_args - 1, pos_args + 1, kw_args, 4, allowed, a);
    const znr_service_t *svc;
    radio_t *self = holder_self(pos_args[0], &svc);
    TARGET_BEGIN(t, ZNR_TARGET_STATION);
    if (a[0].u_obj == mp_const_none) {
        if (a[1].u_obj != mp_const_none || a[2].u_obj != mp_const_none || a[3].u_obj != mp_const_none) {
            mp_raise_ValueError(MP_ERROR_TEXT("ssid required"));
        }
    } else {
        set_ssid(&t, a[0].u_obj);
        set_key(&t, a[1].u_obj);
        set_bssid(&t, a[2].u_obj);
        set_channel(&t, a[3].u_obj);
    }
    TARGET_END();
    return send_target(self, svc, &t);
}
static MP_DEFINE_CONST_FUN_OBJ_KW(radio_connect_obj, 1, radio_connect);
#endif

static mp_obj_t radio_off(mp_obj_t self_in) {
    const znr_service_t *svc;
    radio_t *self = holder_self(self_in, &svc);
    znr_target_t t;
    memset(&t, 0, sizeof(t));
    t.kind = ZNR_TARGET_OFF;
    return send_target(self, svc, &t);
}
static MP_DEFINE_CONST_FUN_OBJ_1(radio_off_obj, radio_off);

static mp_obj_t radio_release(mp_obj_t self_in) {
    const znr_service_t *svc;
    radio_t *self = holder_self(self_in, &svc);
    int rc = svc->release(service_ctx, &self->grant);
    if (rc != ZNR_OK) {
        raise_rc(rc);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(radio_release_obj, radio_release);

static mp_obj_t radio_clients(mp_obj_t self_in) {
    const znr_service_t *svc;
    radio_t *self = holder_self(self_in, &svc);
    uint8_t macs[ZNR_CLIENTS_MAX][6];
    int n = svc->clients(service_ctx, &self->grant, macs, ZNR_CLIENTS_MAX);
    if (n < 0) {
        raise_rc(n);
    }
    if ((uint32_t)n > ZNR_CLIENTS_MAX) {
        n = ZNR_CLIENTS_MAX;
    }
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (int i = 0; i < n; ++i) {
        mp_obj_list_append(list, mp_obj_new_bytes(macs[i], 6));
    }
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_1(radio_clients_obj, radio_clients);

#if !ZNR_HOTSPOT_ONLY
static mp_obj_t radio_configure(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    static const mp_arg_t allowed[] = {
        { MP_QSTR_power, MP_ARG_OBJ, { .u_obj = mp_const_none } },
        { MP_QSTR_country, MP_ARG_OBJ, { .u_obj = mp_const_none } },
    };
    mp_arg_val_t a[2];
    mp_arg_parse_all(n_args - 1, pos_args + 1, kw_args, 2, allowed, a);
    const znr_service_t *svc;
    radio_t *self = holder_self(pos_args[0], &svc);
    znr_config_t c;
    memset(&c, 0, sizeof(c));
    if (a[0].u_obj != mp_const_none) {
        mp_int_t p = mp_obj_get_int(a[0].u_obj);
        if (p < ZNR_POWER_OFF || p > ZNR_POWER_SAVE) {
            mp_raise_ValueError(MP_ERROR_TEXT("power 0..2"));
        }
        c.fields |= ZNR_CONFIG_POWER;
        c.power = (uint8_t)p;
    }
    if (a[1].u_obj != mp_const_none) {
        const uint8_t *p;
        size_t n;
        text_arg(a[1].u_obj, &p, &n);
        if (n != 2 || p[0] < 'A' || p[0] > 'Z' || p[1] < 'A' || p[1] > 'Z') {
            mp_raise_ValueError(MP_ERROR_TEXT("country: two capitals"));
        }
        c.fields |= ZNR_CONFIG_COUNTRY;
        c.country[0] = p[0];
        c.country[1] = p[1];
    }
    if (c.fields == 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("nothing to configure"));
    }
    int rc = svc->configure(service_ctx, &self->grant, &c);
    if (rc != ZNR_OK) {
        raise_rc(rc);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_KW(radio_configure_obj, 1, radio_configure);
#endif

static void radio_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest) {
    if (dest[0] == MP_OBJ_NULL && attr == MP_QSTR_takeover) {
        radio_t *self = MP_OBJ_TO_PTR(self_in);
        dest[0] = mp_obj_new_bool(self->grant.takeover);
    } else if (dest[0] == MP_OBJ_NULL) {
        dest[1] = MP_OBJ_SENTINEL; // methods: the locals dict
    }
}

static const mp_rom_map_elem_t radio_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR_hotspot), MP_ROM_PTR(&radio_hotspot_obj) },
    #if !ZNR_HOTSPOT_ONLY
    { MP_ROM_QSTR(MP_QSTR_connect), MP_ROM_PTR(&radio_connect_obj) },
    { MP_ROM_QSTR(MP_QSTR_configure), MP_ROM_PTR(&radio_configure_obj) },
    #endif
    { MP_ROM_QSTR(MP_QSTR_off), MP_ROM_PTR(&radio_off_obj) },
    { MP_ROM_QSTR(MP_QSTR_release), MP_ROM_PTR(&radio_release_obj) },
    { MP_ROM_QSTR(MP_QSTR_clients), MP_ROM_PTR(&radio_clients_obj) },
};
static MP_DEFINE_CONST_DICT(radio_locals, radio_locals_table);

MP_DEFINE_CONST_OBJ_TYPE(
    znr_radio_type,
    MP_QSTR_Radio,
    MP_TYPE_FLAG_NONE,
    attr, radio_attr,
    locals_dict, &radio_locals
    );
