// SPDX-License-Identifier: Apache-2.0
//
// The familiar WLAN aliases of `znet` (task N59). znet_wlan.h describes the
// guest API, the differences from the vendor class and the caller duties.

#include <stdio.h>
#include <string.h>

#include "py/mperrno.h"
#include "py/objstr.h"
#include "py/runtime.h"

#include "scan.h"
#include "scan_service.h"
#include "zeniba_ipc_py.h"
#include "zeniba_net_ops.h"
#include "zeniba_ops.h"
#include "znet_radio.h"
#include "znet_wlan.h"

typedef struct {
    mp_obj_base_t base;
    uint8_t itf;
} wlan_t;

static const znw_service_t *service;
static void *service_ctx;
static znw_stats_t stats;

// The hotspot the owner staged. It belongs to one claim: the live grant's
// slot, generation and sequence. Another claim finds it cleared.
static struct {
    uint8_t valid;
    uint8_t slot;
    uint32_t generation;
    uint32_t sequence;
    uint8_t has_ssid, ssid_len, has_key, key_len, channel;
    uint8_t protected_;
    uint8_t ssid[ZNR_SSID_MAX];
    uint8_t key[ZNR_KEY_MAX + 1u];
} staged;

// The power mode set through this binding, as a ZNR_POWER_* plus one; 0 if none.
static uint8_t power_set;

// The kind of the last switch the service accepted from this binding (a
// ZNR_TARGET_*), so that a failed start, which settles at mode OFF, reads as
// the failure of that interface only.
static uint8_t last_kind;

// One scan reader per instance slot.
static struct {
    uint8_t used;
    uint32_t generation;
    uint32_t reader;
} readers[ZO_SLOTS];

void znw_bind(const znw_service_t *svc, void *ctx) {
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

// Overwrites a key held in `key` (n bytes, the used length key_len) and counts
// the bytes only if they are really gone.
static void wipe_key(uint8_t *key, size_t n, uint8_t key_len, bool counted) {
    wipe(key, n);
    if (counted && key_len != 0) {
        uint8_t seen = 0;
        for (size_t i = 0; i < n; ++i) {
            seen |= key[i];
        }
        if (seen == 0) {
            uint32_t s = zno_port_lock();
            stats.key_bytes_wiped += key_len;
            zno_port_unlock(s);
        }
    }
}

static void wipe_target(znr_target_t *t, bool counted) {
    uint8_t key_len = t->has_key ? t->key_len : 0;
    wipe_key(t->key, sizeof(t->key), key_len, counted);
    wipe(t, sizeof(*t));
}

static void clear_staged(void) {
    uint8_t had = staged.valid;
    uint8_t key_len = staged.has_key ? staged.key_len : 0;
    wipe_key(staged.key, sizeof(staged.key), key_len, true);
    wipe(&staged, sizeof(staged));
    if (had) {
        count(&stats.staged_wiped);
    }
}

static void cancel_reader(uint8_t slot) {
    uint32_t s = zno_port_lock();
    bool used = readers[slot].used;
    uint32_t reader = readers[slot].reader;
    readers[slot].used = 0;
    zno_port_unlock(s);
    if (used) {
        zn_scansvc_cancel(reader, znw_port_now_ms());
        count(&stats.scan_cancels);
    }
}

void znw_owner_stopped(uint8_t slot, uint32_t generation) {
    (void)generation;
    if (slot < ZO_SLOTS) {
        cancel_reader(slot);
    }
    if (staged.valid && staged.slot == slot) {
        clear_staged();
    }
}

void znw_reset(void) {
    for (uint8_t s = 0; s < ZO_SLOTS; ++s) {
        cancel_reader(s);
    }
    clear_staged();
    uint32_t lock = zno_port_lock();
    power_set = 0;
    last_kind = 0;
    zno_port_unlock(lock);
    memset(&stats, 0, sizeof(stats));
}

znw_stats_t znw_stats(void) {
    uint32_t s = zno_port_lock();
    znw_stats_t copy = stats;
    zno_port_unlock(s);
    return copy;
}

// ---- errors and helpers --------------------------------------------------------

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

// The caller's own live claim, or EPERM. Reads the holder right now; a
// released, replaced or earlier-generation claim never matches.
static const znr_service_t *need_authority(znr_grant_t *grant, void **ctx) {
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    const znr_service_t *svc = znr_service(ctx);
    if (svc == NULL) {
        mp_raise_OSError(MP_ENODEV);
    }
    memset(grant, 0, sizeof(*grant));
    if (!znr_holder(grant) || grant->slot != slot || grant->generation != generation) {
        count(&stats.refused);
        mp_raise_OSError(MP_EPERM);
    }
    count(&stats.setters);
    return svc;
}

// The staged hotspot of this grant; a different claim's is cleared first.
static void stage_for(const znr_grant_t *g) {
    if (staged.valid && (staged.slot != g->slot || staged.generation != g->generation || staged.sequence != g->sequence)) {
        clear_staged();
    }
    staged.valid = 1;
    staged.slot = g->slot;
    staged.generation = g->generation;
    staged.sequence = g->sequence;
}

static bool is_sta(mp_obj_t self_in) {
    return ((wlan_t *)MP_OBJ_TO_PTR(self_in))->itf == ZNW_STA_IF;
}

static void need_sta(mp_obj_t self_in) {
    if (!is_sta(self_in)) {
        mp_raise_ValueError(MP_ERROR_TEXT("STA required"));
    }
}

static zn_link_snapshot_t link_now(void) {
    zn_link_snapshot_t s;
    znr_link(&s);
    return s;
}

// The snapshot as seen by one interface: only the mode's own interface has
// readings.
static bool mine(mp_obj_t self_in, const zn_link_snapshot_t *s) {
    return s->mode == (is_sta(self_in) ? ZN_LINK_MODE_STATION : ZN_LINK_MODE_HOTSPOT);
}

static bool up_or_starting(const zn_link_snapshot_t *s) {
    return s->phase == ZN_LINK_PHASE_STARTING || s->phase == ZN_LINK_PHASE_UP;
}

// MicroPython's own test for a str (its unicode check is lax: lead byte, then
// the matching number of continuation bytes). SSIDs are raw bytes.
static bool utf8_ok(const uint8_t *p, size_t n) {
    size_t i = 0;
    while (i < n) {
        uint8_t c = p[i++];
        if (c < 0x80) {
            continue;
        }
        if ((c & 0xC0) == 0x80) {
            return false;
        }
        for (uint8_t m = 0x40; c & m; m >>= 1) {
            if (i >= n || (p[i] & 0xC0) != 0x80) {
                return false;
            }
            ++i;
        }
    }
    return true;
}

static mp_obj_t text_or_bytes(const uint8_t *p, size_t n) {
    if (utf8_ok(p, n)) {
        return mp_obj_new_str((const char *)p, n);
    }
    return mp_obj_new_bytes(p, n);
}

static mp_obj_t fmt_ip(const uint8_t *a) {
    char buf[16];
    int n = snprintf(buf, sizeof(buf), "%u.%u.%u.%u", a[0], a[1], a[2], a[3]);
    return mp_obj_new_str(buf, (size_t)n);
}

static void text_arg(mp_obj_t o, const uint8_t **p, size_t *len) {
    if (!mp_obj_is_str_or_bytes(o)) {
        mp_raise_TypeError(MP_ERROR_TEXT("str or bytes expected"));
    }
    GET_STR_DATA_LEN(o, data, n);
    *p = data;
    *len = n;
}

// ---- argument parsing ----------------------------------------------------------

static void parse_ssid(mp_obj_t o, uint8_t *dst, uint8_t *len) {
    const uint8_t *p;
    size_t n;
    text_arg(o, &p, &n);
    if (n == 0 || n > ZNR_SSID_MAX) {
        mp_raise_ValueError(MP_ERROR_TEXT("ssid 1..32 bytes"));
    }
    memcpy(dst, p, n);
    *len = (uint8_t)n;
}

// 8..63 printable ASCII bytes. An explicit empty or invalid key is never open.
static void parse_key(mp_obj_t o, uint8_t *dst, uint8_t *len) {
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
    memcpy(dst, p, n);
    *len = (uint8_t)n;
}

static uint8_t parse_channel(mp_obj_t o) {
    mp_int_t c = mp_obj_get_int(o);
    if (c < 0 || c > 14) {
        mp_raise_ValueError(MP_ERROR_TEXT("channel 0..14"));
    }
    return (uint8_t)c;
}

// -1 or SEC_OPEN with no key, or SEC_WPA_WPA2 with one. Returns whether the
// network is protected.
static bool parse_security(mp_int_t security, bool has_key) {
    if (security == -1) {
        return has_key;
    }
    if (security == ZNW_SEC_OPEN) {
        if (has_key) {
            mp_raise_ValueError(MP_ERROR_TEXT("open security with a key"));
        }
        return false;
    }
    if (security == ZNW_SEC_WPA_WPA2) {
        if (!has_key) {
            mp_raise_ValueError(MP_ERROR_TEXT("security needs a key"));
        }
        return true;
    }
    mp_raise_ValueError(MP_ERROR_TEXT("unsupported security"));
}

static bool pm_to_power(mp_int_t pm, uint8_t *power) {
    if (pm == ZNW_PM_NONE) {
        *power = ZNR_POWER_OFF;
    } else if (pm == ZNW_PM_PERFORMANCE) {
        *power = ZNR_POWER_BALANCED;
    } else if (pm == ZNW_PM_POWERSAVE) {
        *power = ZNR_POWER_SAVE;
    } else {
        return false;
    }
    return true;
}

static mp_int_t power_to_pm(uint8_t power) {
    return power == ZNR_POWER_OFF ? ZNW_PM_NONE : power == ZNR_POWER_SAVE ? ZNW_PM_POWERSAVE : ZNW_PM_PERFORMANCE;
}

static bool parse_ipv4(mp_obj_t o, uint8_t out[4]) {
    if (!mp_obj_is_str(o)) {
        mp_raise_TypeError(MP_ERROR_TEXT("address string expected"));
    }
    GET_STR_DATA_LEN(o, s, n);
    size_t i = 0;
    for (int part = 0; part < 4; ++part) {
        uint32_t v = 0;
        size_t digits = 0;
        while (i < n && s[i] >= '0' && s[i] <= '9') {
            v = v * 10 + (s[i] - '0');
            if (++digits > 3 || v > 255) {
                return false;
            }
            ++i;
        }
        if (digits == 0) {
            return false;
        }
        out[part] = (uint8_t)v;
        if (part < 3) {
            if (i >= n || s[i] != '.') {
                return false;
            }
            ++i;
        }
    }
    return i == n;
}

static void ipv4_arg(mp_obj_t o, uint8_t out[4]) {
    if (!parse_ipv4(o, out)) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid address"));
    }
}

// A contiguous netmask as its prefix length.
static uint8_t prefix_arg(mp_obj_t o) {
    uint8_t m[4];
    ipv4_arg(o, m);
    uint32_t mask = (uint32_t)m[0] << 24 | (uint32_t)m[1] << 16 | (uint32_t)m[2] << 8 | m[3];
    uint32_t inv = ~mask;
    if ((inv & (inv + 1u)) != 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid netmask"));
    }
    uint8_t prefix = 0;
    for (uint32_t b = mask; b != 0; b <<= 1) {
        prefix++;
    }
    return prefix;
}

// ---- the object ------------------------------------------------------------------

static const wlan_t wlan_objs[2] = {
    {{&znw_wlan_type}, ZNW_STA_IF},
    {{&znw_wlan_type}, ZNW_AP_IF},
};

static mp_obj_t wlan_make_new(const mp_obj_type_t *type, size_t n_args, size_t n_kw, const mp_obj_t *args) {
    (void)type;
    mp_arg_check_num(n_args, n_kw, 0, 1, false);
    mp_int_t id = n_args == 0 ? ZNW_STA_IF : mp_obj_get_int(args[0]);
    if (id != ZNW_STA_IF && id != ZNW_AP_IF) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid WLAN interface"));
    }
    return MP_OBJ_FROM_PTR(&wlan_objs[id]);
}

// ---- active, connect, disconnect ----------------------------------------------------

static mp_obj_t send_target(const znr_service_t *svc, void *ctx, const znr_grant_t *g, znr_target_t *t) {
    uint8_t kind = t->kind;
    int rc = svc->switch_to(ctx, g, t);
    wipe_target(t, true);
    if (rc != ZNR_OK) {
        raise_rc(rc);
    }
    uint32_t s = zno_port_lock();
    last_kind = kind;
    zno_port_unlock(s);
    return mp_const_none;
}

static mp_obj_t off_if_mine(mp_obj_t self_in, const znr_service_t *svc, void *ctx, const znr_grant_t *g) {
    zn_link_snapshot_t s = link_now();
    if (!mine(self_in, &s) || s.phase == ZN_LINK_PHASE_DOWN || s.phase == ZN_LINK_PHASE_STOPPING) {
        return mp_const_none;
    }
    znr_target_t t;
    memset(&t, 0, sizeof(t));
    t.kind = ZNR_TARGET_OFF;
    return send_target(svc, ctx, g, &t);
}

static mp_obj_t wlan_active(size_t n_args, const mp_obj_t *args) {
    if (n_args == 1) {
        zn_link_snapshot_t s = link_now();
        return mp_obj_new_bool(mine(args[0], &s) && up_or_starting(&s));
    }
    void *ctx;
    znr_grant_t g;
    const znr_service_t *svc = need_authority(&g, &ctx);
    if (!mp_obj_is_true(args[1])) {
        return off_if_mine(args[0], svc, ctx, &g);
    }
    zn_link_snapshot_t s = link_now();
    if (mine(args[0], &s) && up_or_starting(&s)) {
        return mp_const_none;
    }
    znr_target_t t;
    memset(&t, 0, sizeof(t));
    if (is_sta(args[0])) {
        t.kind = ZNR_TARGET_STATION; // the saved selection
    } else {
        stage_for(&g);
        if (!staged.has_ssid) {
            mp_raise_OSError(MP_EINVAL);
        }
        t.kind = ZNR_TARGET_HOTSPOT;
        t.has_ssid = 1;
        t.ssid_len = staged.ssid_len;
        memcpy(t.ssid, staged.ssid, staged.ssid_len);
        t.channel = staged.channel;
        if (staged.protected_) {
            t.has_key = 1;
            t.key_len = staged.key_len;
            memcpy(t.key, staged.key, staged.key_len);
        }
    }
    return send_target(svc, ctx, &g, &t);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(wlan_active_obj, 1, 2, wlan_active);

static mp_obj_t wlan_connect(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum { ARG_ssid, ARG_key, ARG_auth, ARG_security, ARG_bssid, ARG_channel };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_ssid, MP_ARG_REQUIRED | MP_ARG_OBJ, { .u_obj = MP_OBJ_NULL } },
        { MP_QSTR_key, MP_ARG_OBJ, { .u_obj = mp_const_none } },
        { MP_QSTR_auth, MP_ARG_KW_ONLY | MP_ARG_INT, { .u_int = -1 } },
        { MP_QSTR_security, MP_ARG_KW_ONLY | MP_ARG_INT, { .u_int = -1 } },
        { MP_QSTR_bssid, MP_ARG_KW_ONLY | MP_ARG_OBJ, { .u_obj = mp_const_none } },
        { MP_QSTR_channel, MP_ARG_KW_ONLY | MP_ARG_OBJ, { .u_obj = mp_const_none } },
    };
    mp_arg_val_t a[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args - 1, pos_args + 1, kw_args, MP_ARRAY_SIZE(allowed), allowed, a);
    need_sta(pos_args[0]);
    void *ctx;
    znr_grant_t g;
    const znr_service_t *svc = need_authority(&g, &ctx);
    znr_target_t t;
    memset(&t, 0, sizeof(t));
    t.kind = ZNR_TARGET_STATION;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) != 0) {
        wipe_target(&t, true);
        nlr_jump(nlr.ret_val);
    }
    parse_ssid(a[ARG_ssid].u_obj, t.ssid, &t.ssid_len);
    t.has_ssid = 1;
    if (a[ARG_key].u_obj != mp_const_none) {
        parse_key(a[ARG_key].u_obj, t.key, &t.key_len);
        t.has_key = 1;
    }
    mp_int_t security = a[ARG_auth].u_int != -1 ? a[ARG_auth].u_int : a[ARG_security].u_int;
    (void)parse_security(security, t.has_key);
    if (a[ARG_bssid].u_obj != mp_const_none) {
        const uint8_t *p;
        size_t n;
        text_arg(a[ARG_bssid].u_obj, &p, &n);
        if (!mp_obj_is_type(a[ARG_bssid].u_obj, &mp_type_bytes) || n != 6) {
            mp_raise_ValueError(MP_ERROR_TEXT("bssid 6 bytes"));
        }
        memcpy(t.bssid, p, 6);
        t.has_bssid = 1;
    }
    if (a[ARG_channel].u_obj != mp_const_none) {
        t.channel = parse_channel(a[ARG_channel].u_obj);
    }
    nlr_pop();
    return send_target(svc, ctx, &g, &t);
}
static MP_DEFINE_CONST_FUN_OBJ_KW(wlan_connect_obj, 1, wlan_connect);

static mp_obj_t wlan_disconnect(mp_obj_t self_in) {
    need_sta(self_in);
    void *ctx;
    znr_grant_t g;
    const znr_service_t *svc = need_authority(&g, &ctx);
    return off_if_mine(self_in, svc, ctx, &g);
}
static MP_DEFINE_CONST_FUN_OBJ_1(wlan_disconnect_obj, wlan_disconnect);

// ---- isconnected and status ------------------------------------------------------------

static mp_obj_t wlan_isconnected(mp_obj_t self_in) {
    zn_link_snapshot_t s = link_now();
    bool up = mine(self_in, &s) && s.phase == ZN_LINK_PHASE_UP;
    if (up && is_sta(self_in)) {
        up = (s.valid & ZN_LINK_HAS_ADDRESS) != 0;
    }
    return mp_obj_new_bool(up);
}
static MP_DEFINE_CONST_FUN_OBJ_1(wlan_isconnected_obj, wlan_isconnected);

static mp_int_t failure_status(const zn_link_snapshot_t *s) {
    return s->cause == ZN_LINK_CAUSE_AUTH ? ZNW_STAT_WRONG_PASSWORD
           : s->cause == ZN_LINK_CAUSE_NOT_FOUND ? ZNW_STAT_NO_AP_FOUND
           : ZNW_STAT_CONNECT_FAIL;
}

static mp_int_t link_status(mp_obj_t self_in, const zn_link_snapshot_t *s) {
    if (!mine(self_in, s)) {
        // A start that failed settles at off, with its cause.
        uint32_t lock = zno_port_lock();
        uint8_t kind = last_kind;
        zno_port_unlock(lock);
        bool failed = s->mode == ZN_LINK_MODE_OFF && s->phase == ZN_LINK_PHASE_DOWN
            && kind == (is_sta(self_in) ? ZNR_TARGET_STATION : ZNR_TARGET_HOTSPOT)
            && (s->cause == ZN_LINK_CAUSE_AUTH || s->cause == ZN_LINK_CAUSE_NOT_FOUND
                || s->cause == ZN_LINK_CAUSE_DRIVER || s->cause == ZN_LINK_CAUSE_TIMEOUT);
        return failed ? failure_status(s) : ZNW_STAT_IDLE;
    }
    switch (s->phase) {
        case ZN_LINK_PHASE_UP:
            return !is_sta(self_in) || (s->valid & ZN_LINK_HAS_ADDRESS) ? ZNW_STAT_GOT_IP : ZNW_STAT_CONNECT_NO_IP;
        case ZN_LINK_PHASE_STARTING:
            return is_sta(self_in) && s->dhcp == ZN_LINK_DHCP_CLIENT_PENDING ? ZNW_STAT_CONNECT_NO_IP : ZNW_STAT_CONNECTING;
        case ZN_LINK_PHASE_FAILED:
            return failure_status(s);
        default:
            return ZNW_STAT_IDLE;
    }
}

static mp_obj_t wlan_status(size_t n_args, const mp_obj_t *args) {
    zn_link_snapshot_t s = link_now();
    if (n_args == 1) {
        return MP_OBJ_NEW_SMALL_INT(link_status(args[0], &s));
    }
    switch (mp_obj_str_get_qstr(args[1])) {
        case MP_QSTR_rssi:
            need_sta(args[0]);
            if (!mine(args[0], &s) || !(s.valid & ZN_LINK_HAS_RSSI)) {
                mp_raise_OSError(MP_ENOTCONN);
            }
            return MP_OBJ_NEW_SMALL_INT(s.rssi);
        case MP_QSTR_stations: {
            if (is_sta(args[0])) {
                mp_raise_ValueError(MP_ERROR_TEXT("AP required"));
            }
            void *ctx;
            znr_grant_t g;
            const znr_service_t *svc = need_authority(&g, &ctx);
            uint8_t macs[ZNR_CLIENTS_MAX][6];
            int n = svc->clients(ctx, &g, macs, ZNR_CLIENTS_MAX);
            if (n < 0) {
                raise_rc(n);
            }
            if ((uint32_t)n > ZNR_CLIENTS_MAX) {
                n = ZNR_CLIENTS_MAX;
            }
            mp_obj_t list = mp_obj_new_list(0, NULL);
            for (int i = 0; i < n; ++i) {
                mp_obj_t one[1] = {mp_obj_new_bytes(macs[i], 6)};
                mp_obj_list_append(list, mp_obj_new_tuple(1, one));
            }
            return list;
        }
        default:
            mp_raise_ValueError(MP_ERROR_TEXT("unknown status param"));
    }
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(wlan_status_obj, 1, 2, wlan_status);

// ---- config ----------------------------------------------------------------------------

// The staged hotspot, if it is the live claim's and the caller's own.
static bool staged_mine(void) {
    if (!staged.valid) {
        return false;
    }
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    znr_grant_t g;
    return staged.valid && znr_holder(&g) && g.slot == slot && g.generation == generation
        && staged.slot == slot && staged.generation == generation && staged.sequence == g.sequence;
}

static mp_obj_t config_get(mp_obj_t self_in, qstr key) {
    zn_link_snapshot_t s = link_now();
    switch (key) {
        case MP_QSTR_ssid:
        case MP_QSTR_essid:
            if (mine(self_in, &s) && (s.valid & ZN_LINK_HAS_SSID) && s.phase != ZN_LINK_PHASE_STOPPING) {
                return text_or_bytes(s.ssid, s.ssid_length > ZNR_SSID_MAX ? ZNR_SSID_MAX : s.ssid_length);
            }
            if (!is_sta(self_in) && staged_mine() && staged.has_ssid) {
                return text_or_bytes(staged.ssid, staged.ssid_len);
            }
            return mp_obj_new_str("", 0);
        case MP_QSTR_channel:
            if (mine(self_in, &s) && (s.valid & ZN_LINK_HAS_CHANNEL)) {
                return MP_OBJ_NEW_SMALL_INT(s.channel);
            }
            return MP_OBJ_NEW_SMALL_INT(!is_sta(self_in) && staged_mine() ? staged.channel : 0);
        case MP_QSTR_mac:
            if (!(s.valid & ZN_LINK_HAS_MAC)) {
                mp_raise_OSError(MP_ENODEV);
            }
            return mp_obj_new_bytes(s.mac, 6);
        case MP_QSTR_pm: {
            uint32_t lock = zno_port_lock();
            uint8_t set = power_set;
            zno_port_unlock(lock);
            if (set != 0) {
                return MP_OBJ_NEW_SMALL_INT(power_to_pm(set - 1));
            }
            return MP_OBJ_NEW_SMALL_INT((s.valid & ZN_LINK_HAS_POWER_SAVE) && !s.power_save ? ZNW_PM_NONE : ZNW_PM_PERFORMANCE);
        }
        case MP_QSTR_security:
            if (is_sta(self_in)) {
                mp_raise_ValueError(MP_ERROR_TEXT("AP required"));
            }
            return MP_OBJ_NEW_SMALL_INT(staged_mine() && staged.protected_ ? ZNW_SEC_WPA_WPA2 : ZNW_SEC_OPEN);
        case MP_QSTR_key:
        case MP_QSTR_password:
            mp_raise_ValueError(MP_ERROR_TEXT("write only"));
        default:
            mp_raise_ValueError(MP_ERROR_TEXT("unknown config param"));
    }
}

typedef struct {
    uint8_t has_ssid, ssid_len, has_key, key_len, channel, has_channel, has_security, protected_;
    uint8_t has_power, power, has_country, country[2];
    uint8_t ssid[ZNR_SSID_MAX];
    uint8_t key[ZNR_KEY_MAX + 1u];
} cfg_t;

static void wipe_cfg(cfg_t *c, bool counted) {
    wipe_key(c->key, sizeof(c->key), c->has_key ? c->key_len : 0, counted);
    wipe(c, sizeof(*c));
}

static void config_parse(bool sta, qstr key, mp_obj_t v, cfg_t *c, mp_int_t *security) {
    switch (key) {
        case MP_QSTR_ssid:
        case MP_QSTR_essid:
            if (sta) {
                mp_raise_ValueError(MP_ERROR_TEXT("AP required"));
            }
            parse_ssid(v, c->ssid, &c->ssid_len);
            c->has_ssid = 1;
            break;
        case MP_QSTR_key:
        case MP_QSTR_password:
            if (sta) {
                mp_raise_ValueError(MP_ERROR_TEXT("AP required"));
            }
            parse_key(v, c->key, &c->key_len);
            c->has_key = 1;
            break;
        case MP_QSTR_channel:
            if (sta) {
                mp_raise_ValueError(MP_ERROR_TEXT("AP required"));
            }
            c->channel = parse_channel(v);
            c->has_channel = 1;
            break;
        case MP_QSTR_security:
            if (sta) {
                mp_raise_ValueError(MP_ERROR_TEXT("AP required"));
            }
            *security = mp_obj_get_int(v);
            c->has_security = 1;
            break;
        case MP_QSTR_pm:
            if (!pm_to_power(mp_obj_get_int(v), &c->power)) {
                mp_raise_ValueError(MP_ERROR_TEXT("unsupported pm"));
            }
            c->has_power = 1;
            break;
        case MP_QSTR_country: {
            const uint8_t *p;
            size_t n;
            text_arg(v, &p, &n);
            if (n != 2 || p[0] < 'A' || p[0] > 'Z' || p[1] < 'A' || p[1] > 'Z') {
                mp_raise_ValueError(MP_ERROR_TEXT("country: two capitals"));
            }
            c->country[0] = p[0];
            c->country[1] = p[1];
            c->has_country = 1;
            break;
        }
        default:
            mp_raise_ValueError(MP_ERROR_TEXT("unknown config param"));
    }
}

static mp_obj_t wlan_config(size_t n_args, const mp_obj_t *args, mp_map_t *kwargs) {
    if (kwargs->used == 0) {
        if (n_args != 2) {
            mp_raise_TypeError(MP_ERROR_TEXT("must query one param"));
        }
        return config_get(args[0], mp_obj_str_get_qstr(args[1]));
    }
    if (n_args != 1) {
        mp_raise_TypeError(MP_ERROR_TEXT("can't specify pos and kw args"));
    }
    void *ctx;
    znr_grant_t g;
    const znr_service_t *svc = need_authority(&g, &ctx);
    bool sta = is_sta(args[0]);
    cfg_t c;
    memset(&c, 0, sizeof(c));
    nlr_buf_t nlr;
    if (nlr_push(&nlr) != 0) {
        wipe_cfg(&c, true);
        nlr_jump(nlr.ret_val);
    }
    mp_int_t security = -1;
    for (size_t i = 0; i < kwargs->alloc; ++i) {
        if (MP_MAP_SLOT_IS_FILLED(kwargs, i)) {
            config_parse(sta, mp_obj_str_get_qstr(kwargs->table[i].key), kwargs->table[i].value, &c, &security);
        }
    }
    // The hotspot as it will be, checked before anything is applied.
    if (!sta) {
        stage_for(&g);
    }
    bool has_key = c.has_key || (!sta && staged.has_key);
    if (c.has_security || c.has_key) {
        c.protected_ = parse_security(c.has_security ? security : -1, has_key);
    }
    nlr_pop();
    if (c.has_power || c.has_country) {
        znr_config_t rc;
        memset(&rc, 0, sizeof(rc));
        if (c.has_power) {
            rc.fields |= ZNR_CONFIG_POWER;
            rc.power = c.power;
        }
        if (c.has_country) {
            rc.fields |= ZNR_CONFIG_COUNTRY;
            memcpy(rc.country, c.country, 2);
        }
        int r = svc->configure(ctx, &g, &rc);
        if (r != ZNR_OK) {
            wipe_cfg(&c, true);
            raise_rc(r);
        }
        if (c.has_power) {
            uint32_t lock = zno_port_lock();
            power_set = c.power + 1u;
            zno_port_unlock(lock);
        }
    }
    if (!sta) {
        if (c.has_ssid) {
            memcpy(staged.ssid, c.ssid, c.ssid_len);
            staged.ssid_len = c.ssid_len;
            staged.has_ssid = 1;
        }
        if (c.has_channel) {
            staged.channel = c.channel;
        }
        if (c.has_key) {
            wipe_key(staged.key, sizeof(staged.key), staged.has_key ? staged.key_len : 0, true);
            memcpy(staged.key, c.key, c.key_len);
            staged.key_len = c.key_len;
            staged.has_key = 1;
        }
        if (c.has_key || c.has_security) {
            staged.protected_ = c.protected_;
        }
    }
    wipe_cfg(&c, true);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_KW(wlan_config_obj, 1, wlan_config);

// ---- ifconfig and ipconfig ---------------------------------------------------------------

static void addresses(mp_obj_t self_in, const zn_link_snapshot_t *s, uint8_t ip[4], uint8_t mask[4], uint8_t gw[4], uint8_t dns[4]) {
    memset(ip, 0, 4);
    memset(mask, 0, 4);
    memset(gw, 0, 4);
    memset(dns, 0, 4);
    if (!mine(self_in, s)) {
        return;
    }
    if (s->valid & ZN_LINK_HAS_ADDRESS) {
        memcpy(ip, s->address, 4);
        memcpy(mask, s->netmask, 4);
    }
    if (s->valid & ZN_LINK_HAS_GATEWAY) {
        memcpy(gw, s->gateway, 4);
    }
    if (s->valid & ZN_LINK_HAS_DNS) {
        memcpy(dns, s->dns, 4);
    }
}

static mp_obj_t apply_address(const znr_grant_t *g, const znw_address_t *a) {
    if (service == NULL) {
        mp_raise_OSError(MP_ENODEV);
    }
    int rc = service->set_address(service_ctx, g, a);
    if (rc != ZNR_OK) {
        raise_rc(rc);
    }
    return mp_const_none;
}

static mp_obj_t wlan_ifconfig(size_t n_args, const mp_obj_t *args) {
    if (n_args == 1) {
        zn_link_snapshot_t s = link_now();
        uint8_t ip[4], mask[4], gw[4], dns[4];
        addresses(args[0], &s, ip, mask, gw, dns);
        mp_obj_t t[4] = {fmt_ip(ip), fmt_ip(mask), fmt_ip(gw), fmt_ip(dns)};
        return mp_obj_new_tuple(4, t);
    }
    need_sta(args[0]);
    void *ctx;
    znr_grant_t g;
    (void)need_authority(&g, &ctx);
    znw_address_t a;
    memset(&a, 0, sizeof(a));
    if (mp_obj_is_str(args[1])) {
        GET_STR_DATA_LEN(args[1], s, n);
        if (n != 4 || memcmp(s, "dhcp", 4) != 0) {
            mp_raise_ValueError(MP_ERROR_TEXT("'dhcp' or a 4-tuple"));
        }
        a.dhcp = 1;
    } else {
        size_t len;
        mp_obj_t *items;
        mp_obj_get_array(args[1], &len, &items);
        if (len != 4) {
            mp_raise_ValueError(MP_ERROR_TEXT("need ip, mask, gateway, dns"));
        }
        ipv4_arg(items[0], a.address);
        a.prefix = prefix_arg(items[1]);
        ipv4_arg(items[2], a.gateway);
        ipv4_arg(items[3], a.dns);
    }
    return apply_address(&g, &a);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(wlan_ifconfig_obj, 1, 2, wlan_ifconfig);

static mp_obj_t wlan_ipconfig(size_t n_args, const mp_obj_t *args, mp_map_t *kwargs) {
    if (kwargs->used == 0) {
        if (n_args != 2) {
            mp_raise_TypeError(MP_ERROR_TEXT("must query one param"));
        }
        zn_link_snapshot_t s = link_now();
        uint8_t ip[4], mask[4], gw[4], dns[4];
        addresses(args[0], &s, ip, mask, gw, dns);
        switch (mp_obj_str_get_qstr(args[1])) {
            case MP_QSTR_dhcp4:
                return mp_obj_new_bool(mine(args[0], &s) && (s.dhcp == ZN_LINK_DHCP_CLIENT_PENDING || s.dhcp == ZN_LINK_DHCP_CLIENT_BOUND));
            case MP_QSTR_has_dhcp4:
                return mp_obj_new_bool(mine(args[0], &s) && s.dhcp == ZN_LINK_DHCP_CLIENT_BOUND);
            case MP_QSTR_addr4: {
                mp_obj_t t[2] = {fmt_ip(ip), fmt_ip(mask)};
                return mp_obj_new_tuple(2, t);
            }
            case MP_QSTR_gw4:
                return fmt_ip(gw);
            case MP_QSTR_dns:
                return fmt_ip(dns);
            default:
                mp_raise_ValueError(MP_ERROR_TEXT("unexpected key"));
        }
    }
    if (n_args != 1) {
        mp_raise_TypeError(MP_ERROR_TEXT("can't specify pos and kw args"));
    }
    need_sta(args[0]);
    void *ctx;
    znr_grant_t g;
    (void)need_authority(&g, &ctx);
    znw_address_t a;
    memset(&a, 0, sizeof(a));
    bool dhcp = false, has_addr = false, has_gw = false, has_dns = false;
    for (size_t i = 0; i < kwargs->alloc; ++i) {
        if (!MP_MAP_SLOT_IS_FILLED(kwargs, i)) {
            continue;
        }
        mp_obj_t v = kwargs->table[i].value;
        switch (mp_obj_str_get_qstr(kwargs->table[i].key)) {
            case MP_QSTR_dhcp4:
                if (!mp_obj_is_true(v)) {
                    mp_raise_ValueError(MP_ERROR_TEXT("static needs addr4, gw4 and dns"));
                }
                dhcp = true;
                break;
            case MP_QSTR_addr4: {
                size_t len;
                mp_obj_t *items;
                mp_obj_get_array(v, &len, &items);
                if (len != 2) {
                    mp_raise_ValueError(MP_ERROR_TEXT("addr4 is (ip, mask)"));
                }
                ipv4_arg(items[0], a.address);
                a.prefix = prefix_arg(items[1]);
                has_addr = true;
                break;
            }
            case MP_QSTR_gw4:
                ipv4_arg(v, a.gateway);
                has_gw = true;
                break;
            case MP_QSTR_dns:
                ipv4_arg(v, a.dns);
                has_dns = true;
                break;
            default:
                mp_raise_ValueError(MP_ERROR_TEXT("unexpected key"));
        }
    }
    if (dhcp) {
        if (has_addr || has_gw || has_dns) {
            mp_raise_ValueError(MP_ERROR_TEXT("dhcp4 with a static address"));
        }
        memset(&a, 0, sizeof(a));
        a.dhcp = 1;
    } else if (!(has_addr && has_gw && has_dns)) {
        mp_raise_ValueError(MP_ERROR_TEXT("static needs addr4, gw4 and dns"));
    }
    return apply_address(&g, &a);
}
static MP_DEFINE_CONST_FUN_OBJ_KW(wlan_ipconfig_obj, 1, wlan_ipconfig);

// ---- scan --------------------------------------------------------------------------------

typedef struct {
    bool has_ssid;
    const uint8_t *ssid;
    size_t ssid_len;
    const uint8_t *bssid;
} scan_filter_t;

static void scan_args(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args, scan_filter_t *f) {
    enum { ARG_passive, ARG_ssid, ARG_essid, ARG_bssid };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_passive, MP_ARG_KW_ONLY | MP_ARG_BOOL, { .u_bool = false } },
        { MP_QSTR_ssid, MP_ARG_KW_ONLY | MP_ARG_OBJ, { .u_obj = mp_const_none } },
        { MP_QSTR_essid, MP_ARG_KW_ONLY | MP_ARG_OBJ, { .u_obj = mp_const_none } },
        { MP_QSTR_bssid, MP_ARG_KW_ONLY | MP_ARG_OBJ, { .u_obj = mp_const_none } },
    };
    mp_arg_val_t a[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args - 1, pos_args + 1, kw_args, MP_ARRAY_SIZE(allowed), allowed, a);
    need_sta(pos_args[0]);
    if (a[ARG_passive].u_bool) {
        mp_raise_OSError(MP_EOPNOTSUPP);
    }
    memset(f, 0, sizeof(*f));
    mp_obj_t ssid = a[ARG_ssid].u_obj != mp_const_none ? a[ARG_ssid].u_obj : a[ARG_essid].u_obj;
    if (ssid != mp_const_none) {
        text_arg(ssid, &f->ssid, &f->ssid_len);
        f->has_ssid = true;
    }
    if (a[ARG_bssid].u_obj != mp_const_none) {
        size_t n;
        text_arg(a[ARG_bssid].u_obj, &f->bssid, &n);
        if (!mp_obj_is_type(a[ARG_bssid].u_obj, &mp_type_bytes) || n != 6) {
            mp_raise_ValueError(MP_ERROR_TEXT("bssid 6 bytes"));
        }
    }
}

static void raise_scan_reason(int32_t reason, int32_t err) {
    switch (reason) {
        case ZN_SCANSVC_BUSY:
        case ZN_SCANSVC_JOINING:
        case ZN_SCANSVC_AP:
            mp_raise_OSError(MP_EBUSY);
        case ZN_SCANSVC_FULL:
            mp_raise_OSError(MP_ENOMEM);
        case ZN_SCANSVC_UNSUPPORTED:
            mp_raise_OSError(MP_EOPNOTSUPP);
        case ZN_SCANSVC_TIMEOUT:
            mp_raise_OSError(MP_ETIMEDOUT);
        case ZN_SCANSVC_CANCELLED:
            mp_raise_OSError(MP_ECANCELED);
        case ZN_SCANSVC_LOST:
            mp_raise_OSError(MP_ECONNRESET);
        case ZN_SCANSVC_RADIO:
            mp_raise_OSError(err > 0 ? err : MP_EIO);
        default:
            mp_raise_OSError(MP_EIO);
    }
}

// The instance's reader if it has one, after dropping one of an older
// generation of the slot. Returns whether there is one.
static bool my_reader(uint8_t slot, uint32_t generation, uint32_t *reader) {
    uint32_t s = zno_port_lock();
    bool used = readers[slot].used;
    bool stale = used && readers[slot].generation != generation;
    if (used && !stale) {
        *reader = readers[slot].reader;
    }
    zno_port_unlock(s);
    if (stale) {
        cancel_reader(slot);
        return false;
    }
    return used;
}

// Starts the instance's scan if it has none. Returns true if one was started.
static bool scan_begin(uint8_t slot, uint32_t generation, uint32_t *out) {
    uint32_t reader;
    if (my_reader(slot, generation, out)) {
        return false;
    }
    int32_t err = 0;
    int32_t rc = zn_scansvc_request(0, znw_port_now_ms(), &reader, &err);
    *out = reader;
    if (rc != 0) {
        raise_scan_reason(rc, err);
    }
    count(&stats.scan_starts);
    uint32_t s = zno_port_lock();
    readers[slot].used = 1;
    readers[slot].generation = generation;
    readers[slot].reader = reader;
    zno_port_unlock(s);
    return true;
}

static mp_obj_t wlan_scan_start(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    scan_filter_t f;
    scan_args(n_args, pos_args, kw_args, &f);
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    uint32_t reader;
    (void)scan_begin(slot, generation, &reader);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_KW(wlan_scan_start_obj, 1, wlan_scan_start);

static bool row_wanted(const scan_filter_t *f, const zn_scan_bss_t *r) {
    if (f->has_ssid && (f->ssid_len != r->ssid_len || memcmp(f->ssid, r->ssid, r->ssid_len) != 0)) {
        return false;
    }
    return f->bssid == NULL || memcmp(f->bssid, r->bssid, 6) == 0;
}

static mp_obj_t wlan_scan(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    scan_filter_t f;
    scan_args(n_args, pos_args, kw_args, &f);
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    uint32_t reader = 0;
    if (scan_begin(slot, generation, &reader)) {
        mp_raise_OSError(MP_EAGAIN);
    }
    uint32_t table = 0;
    int32_t err = 0;
    int32_t state = zn_scansvc_state(reader, &table, &err);
    if (state == ZN_SCANSVC_WAITING) {
        mp_raise_OSError(MP_EAGAIN);
    }
    if (state != ZN_SCANSVC_DONE) {
        cancel_reader(slot);
        if (state == ZN_SCANSVC_STALE) {
            mp_raise_OSError(MP_ECANCELED);
        }
        raise_scan_reason(-state, err);
    }
    int rows = zn_scan_bss_count(table);
    if (rows < 0) {
        cancel_reader(slot);
        mp_raise_OSError(MP_ECANCELED);
    }
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (int i = 0; i < rows; ++i) {
        zn_scan_bss_t r;
        if (zn_scan_bss_get(table, i, &r) != 0) {
            cancel_reader(slot);
            mp_raise_OSError(MP_ECANCELED);
        }
        if (!row_wanted(&f, &r)) {
            continue;
        }
        size_t n = r.ssid_len > ZN_SCAN_SSID_MAX ? ZN_SCAN_SSID_MAX : r.ssid_len;
        mp_obj_t t[6] = {
            mp_obj_new_bytes(r.ssid, n),
            mp_obj_new_bytes(r.bssid, 6),
            MP_OBJ_NEW_SMALL_INT(r.channel),
            MP_OBJ_NEW_SMALL_INT(r.rssi),
            MP_OBJ_NEW_SMALL_INT(r.security == 0 ? ZNW_SEC_OPEN : ZNW_SEC_UNKNOWN),
            MP_OBJ_NEW_SMALL_INT(r.hidden != 0),
        };
        mp_obj_list_append(list, mp_obj_new_tuple(6, t));
    }
    // The list is built: now the caller's scan ends.
    cancel_reader(slot);
    count(&stats.scan_reads);
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_KW(wlan_scan_obj, 1, wlan_scan);

// ---- the type -------------------------------------------------------------------------------

static const mp_rom_map_elem_t wlan_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR_active), MP_ROM_PTR(&wlan_active_obj) },
    { MP_ROM_QSTR(MP_QSTR_isconnected), MP_ROM_PTR(&wlan_isconnected_obj) },
    { MP_ROM_QSTR(MP_QSTR_status), MP_ROM_PTR(&wlan_status_obj) },
    { MP_ROM_QSTR(MP_QSTR_config), MP_ROM_PTR(&wlan_config_obj) },
    { MP_ROM_QSTR(MP_QSTR_ifconfig), MP_ROM_PTR(&wlan_ifconfig_obj) },
    { MP_ROM_QSTR(MP_QSTR_ipconfig), MP_ROM_PTR(&wlan_ipconfig_obj) },
    { MP_ROM_QSTR(MP_QSTR_connect), MP_ROM_PTR(&wlan_connect_obj) },
    { MP_ROM_QSTR(MP_QSTR_disconnect), MP_ROM_PTR(&wlan_disconnect_obj) },
    { MP_ROM_QSTR(MP_QSTR_scan_start), MP_ROM_PTR(&wlan_scan_start_obj) },
    { MP_ROM_QSTR(MP_QSTR_scan), MP_ROM_PTR(&wlan_scan_obj) },
    { MP_ROM_QSTR(MP_QSTR_IF_STA), MP_ROM_INT(ZNW_STA_IF) },
    { MP_ROM_QSTR(MP_QSTR_IF_AP), MP_ROM_INT(ZNW_AP_IF) },
    { MP_ROM_QSTR(MP_QSTR_SEC_OPEN), MP_ROM_INT(ZNW_SEC_OPEN) },
    { MP_ROM_QSTR(MP_QSTR_SEC_WPA_WPA2), MP_ROM_INT(ZNW_SEC_WPA_WPA2) },
    { MP_ROM_QSTR(MP_QSTR_SEC_WPA3), MP_ROM_INT(ZNW_SEC_WPA3) },
    { MP_ROM_QSTR(MP_QSTR_SEC_WPA2_WPA3), MP_ROM_INT(ZNW_SEC_WPA2_WPA3) },
    { MP_ROM_QSTR(MP_QSTR_SEC_UNKNOWN), MP_ROM_INT(ZNW_SEC_UNKNOWN) },
    { MP_ROM_QSTR(MP_QSTR_PM_NONE), MP_ROM_INT(ZNW_PM_NONE) },
    { MP_ROM_QSTR(MP_QSTR_PM_PERFORMANCE), MP_ROM_INT(ZNW_PM_PERFORMANCE) },
    { MP_ROM_QSTR(MP_QSTR_PM_POWERSAVE), MP_ROM_INT(ZNW_PM_POWERSAVE) },
};
static MP_DEFINE_CONST_DICT(wlan_locals, wlan_locals_table);

MP_DEFINE_CONST_OBJ_TYPE(
    znw_wlan_type,
    MP_QSTR_WLAN,
    MP_TYPE_FLAG_NONE,
    make_new, wlan_make_new,
    locals_dict, &wlan_locals
    );
