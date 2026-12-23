// SPDX-License-Identifier: Apache-2.0
//
// `_zwtest`: the test side of the N43 binding (firmware/runtime/
// zeniba_wifi_native.c) on the unix port. It plays the three things the
// binding stands on:
//
//   the rules      znx_wifi_* of wifi_rules.rs, the rules of join.rs and
//                  profile_edit.rs as built by the Nix check, wired into
//                  zwn_rules_t. The profile files are the real adapter,
//                  firmware/net/profile_vfs.c, on the FAT of the port.
//   the service    a scripted network service: link, configured network,
//                  join count, live transfers, raising calls, the system
//                  caller flag, power saving and the system time query.
//                  Every call is recorded in an event log that holds no
//                  SSID, no key and no host name.
//   the scan C API zn_scansvc_* and zn_scan_* of scan_service.h and scan.h
//                  as a script. scan_service.c has its own tests (N26).
//
// Synthetic data only.

#include <string.h>

#include "py/objstr.h"
#include "py/runtime.h"

#include "net/scan.h"
#include "net/scan_service.h"
#include "zeniba_wifi_native.h"

// ---- the rules: the production file firmware/src/net/ffi/wifi.rs ----

void znx_wifi_reset(void);
void znx_wifi_attach(const void *service);
void znx_wifi_load(int current, zwn_summary_t *out);
int znx_wifi_valid(int which, const uint8_t *t, size_t n);
int znx_wifi_save(const uint8_t *, size_t, const uint8_t *, size_t, int, zwn_summary_t *, zwn_err_t *);
int znx_wifi_select(const uint8_t *, size_t, zwn_summary_t *, zwn_err_t *);
int znx_wifi_forget(const uint8_t *, size_t, zwn_summary_t *, zwn_err_t *);
int znx_wifi_replace(const uint8_t *, size_t, const uint8_t *, size_t, const uint8_t *, size_t, int, zwn_summary_t *, zwn_err_t *);
int znx_wifi_edit(const uint8_t *, size_t, const uint8_t *, size_t, const uint8_t *, size_t, zwn_summary_t *, zwn_err_t *);
int znx_wifi_start(zwn_err_t *);
void znx_wifi_reconnect(zwn_outcome_t *);
uint32_t znx_wifi_request(void);
int znx_wifi_result(uint32_t, zwn_outcome_t *);
int znx_wifi_poll(zwn_op_t *);
int znx_wifi_join_network(const uint8_t *, size_t, const uint8_t *, size_t, int, const uint8_t *, size_t, int, uint32_t,
    zwn_trial_t *, zwn_err_t *);
int znx_wifi_cancel_join(zwn_trial_t *, zwn_err_t *);
int znx_wifi_trial(zwn_trial_t *);
int znx_wifi_disable(zwn_disabled_t *, zwn_err_t *);
int znx_wifi_forget_network(const uint8_t *, size_t, zwn_forgot_t *, zwn_err_t *);
int znx_wifi_forget_all(int, zwn_forgot_t *, zwn_err_t *);
int znx_wifi_source(void);

static const zwn_rules_t rules = {
    znx_wifi_reset, znx_wifi_attach, znx_wifi_load, znx_wifi_valid, znx_wifi_save, znx_wifi_select, znx_wifi_forget, znx_wifi_replace, znx_wifi_edit, znx_wifi_start,
    znx_wifi_reconnect, znx_wifi_request, znx_wifi_result, znx_wifi_poll, znx_wifi_join_network, znx_wifi_cancel_join, znx_wifi_trial, znx_wifi_disable,
    znx_wifi_forget_network, znx_wifi_forget_all, znx_wifi_source,
};

// ---- the scripted service ----

static struct {
    int system;
    int link;
    int failure;
    uint32_t joins;
    int net_len;
    uint8_t net[ZWN_SSID_MAX];
    int cfg_len; // configured SSID, -1 none
    uint32_t transfers;
    uint32_t ended; // ERR_LINK ends in total
    int power;
    int power_calls;
    // The next call of an operation raises: kind and errno, 0 for none.
    int raise_kind[4];
    int32_t raise_errno[4];
    int interrupt_partial; // ends this many before it raises
    // The system time query.
    uint32_t time_wait;
    uint32_t time_id;
    int time_running;
    int time_ended;
    uint8_t time_code;
    uint32_t time_detail;
    uint32_t time_utc;
    int32_t time_rtt;
    uint32_t time_ignored;
    int time_queries;
    char log[1024];
    size_t log_len;
} sv;

enum { OP_INTERRUPT, OP_LEAVE, OP_CONFIGURE, OP_JOIN };

static void note(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
#include <stdarg.h>
#include <stdio.h>
static void note(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(sv.log + sv.log_len, sizeof(sv.log) - sv.log_len, fmt, ap);
    va_end(ap);
    if (n > 0 && sv.log_len + (size_t)n + 1 < sizeof(sv.log)) {
        sv.log_len += (size_t)n;
        sv.log[sv.log_len++] = '\n';
        sv.log[sv.log_len] = 0;
    }
}

static int raised(int op, int32_t *err) {
    int k = sv.raise_kind[op];
    if (k) {
        *err = sv.raise_errno[op];
        sv.raise_kind[op] = 0;
        note("raise:%d", op);
    }
    return k;
}

static int s_system(void) {
    return sv.system;
}

int zwn_port_system(void) {
    return sv.system;
}

// ---- the serialization of the binding (zwn_port_lock) ----
//
// Every call into the rules runs between these. The scripted service is
// called only by rules, so a service call with the lock not held means the
// binding reached the rules unlocked: lk_bad counts those.
static uint32_t lk_depth, lk_locks, lk_unlocks, lk_max, lk_bad;
void zwn_port_lock(void) {
    lk_locks++;
    if (++lk_depth > lk_max) {
        lk_max = lk_depth;
    }
}
void zwn_port_unlock(void) {
    lk_unlocks++;
    if (lk_depth == 0) {
        lk_bad++;
    } else {
        lk_depth--;
    }
}
#define LOCKED() do { if (lk_depth == 0) lk_bad++; } while (0)

static int s_interrupt(uint32_t *ended, int32_t *err) {
    LOCKED();
    note("interrupt:%u", (unsigned)sv.transfers);
    if (sv.raise_kind[OP_INTERRUPT]) {
        uint32_t n = sv.interrupt_partial < (int)sv.transfers ? (uint32_t)sv.interrupt_partial : sv.transfers;
        *ended += n;
        sv.ended += n;
        sv.transfers -= n;
        return raised(OP_INTERRUPT, err);
    }
    *ended += sv.transfers;
    sv.ended += sv.transfers;
    sv.transfers = 0;
    return 0;
}

static int s_leave(int32_t *err) {
    LOCKED();
    note("leave");
    sv.link = 0;
    return raised(OP_LEAVE, err);
}

static int s_configure(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl, int32_t *err) {
    LOCKED();
    (void)key;
    (void)kl;
    note(ssid ? "configure:set" : "configure:none");
    sv.cfg_len = ssid ? (int)sl : -1;
    sv.net_len = ssid ? (int)sl : -1;
    if (ssid) {
        memcpy(sv.net, ssid, sl);
    }
    return raised(OP_CONFIGURE, err);
}

static int s_join(uint32_t timeout_ms, int once, int32_t *err) {
    LOCKED();
    note("join:%s:%u", once ? "once" : "saved", (unsigned)timeout_ms);
    int k = raised(OP_JOIN, err);
    if (k == 0) {
        sv.joins++;
        sv.link = 1;
        sv.failure = ZWN_FAIL_NONE;
    }
    return k;
}

static void s_off(void) {
    LOCKED();
    note("off");
    sv.link = 0;
}

static void s_fail(int radio) {
    LOCKED();
    note(radio ? "fail:radio" : "fail");
    sv.link = 4;
    if (radio) {
        sv.failure = ZWN_FAIL_RADIO;
    }
}

static int s_link(void) {
    return sv.link;
}
static uint32_t s_joins(void) {
    return sv.joins;
}
static int s_network(uint8_t *buf, size_t cap) {
    if (sv.net_len < 0 || (size_t)sv.net_len > cap) {
        return -1;
    }
    memcpy(buf, sv.net, (size_t)sv.net_len);
    return sv.net_len;
}
static int s_failure(void) {
    return sv.failure;
}
static int s_details(int32_t *rssi, uint32_t *ip) {
    *rssi = -52;
    *ip = 0xC0A80017u; // 192.168.0.23
    return 1;
}
static uint32_t s_transfers(void) {
    return sv.transfers;
}
static void s_power(int on) {
    sv.power = on;
    sv.power_calls++;
    note("power:%d", on);
}
static uint32_t s_time_wait(void) {
    return sv.time_wait;
}
static int s_time_query(const char *host, size_t len, uint16_t port, uint32_t *id, uint32_t *wait) {
    (void)port;
    if (len == 0 || len > 253) {
        return 1;
    }
    for (size_t i = 0; i < len; i++) {
        char c = host[i];
        if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '.' || c == '-')) {
            return 1;
        }
    }
    if (sv.time_running) {
        return 2;
    }
    if (sv.time_wait) {
        *wait = sv.time_wait;
        return 3;
    }
    sv.time_queries++;
    sv.time_running = 1;
    sv.time_ended = 0;
    *id = ++sv.time_id;
    note("time_query:%u", (unsigned)*id);
    return 0;
}
static int s_time_result(uint32_t id, uint8_t *code, uint32_t *detail) {
    if (id != sv.time_id || !sv.time_ended) {
        return 0;
    }
    *code = sv.time_code;
    *detail = sv.time_detail;
    return 1;
}
static int s_time_utc(uint32_t id, uint32_t *s) {
    if (id != sv.time_id || !sv.time_ended || sv.time_code != 0) {
        return 0;
    }
    *s = sv.time_utc;
    return 1;
}
static int s_time_rtt(uint32_t id, int32_t *rtt) {
    if (id != sv.time_id || !sv.time_ended) {
        return 0;
    }
    *rtt = sv.time_rtt;
    return 1;
}
static int s_time_ignored(uint32_t id, uint32_t *n) {
    (void)id;
    *n = sv.time_ignored;
    return 1;
}
static void s_time_cancel(uint32_t id) {
    if (id == sv.time_id && sv.time_running && !sv.time_ended) {
        sv.time_ended = 1;
        sv.time_code = 14;
        sv.time_detail = 0;
        sv.time_rtt = -1;
        sv.time_running = 0;
        note("time_cancel");
    }
}

// The first eleven fields are the prefix wifi_rules.rs reads (ZService).
static const zwn_service_t service = {
    s_system, s_interrupt, s_leave, s_configure, s_join, s_off, s_fail, s_link, s_joins, s_network, s_failure,
    s_details, s_transfers, s_power, s_time_wait, s_time_query, s_time_result, s_time_utc, s_time_rtt,
    s_time_ignored, s_time_cancel,
};

// ---- the scan C API as a script ----

static struct {
    int refuse; // ZN_SCANSVC_* refusal of the next request, 0 none
    uint32_t next_reader;
    uint32_t epoch;
    uint32_t reader;       // the live reader, 0 none
    uint32_t reader_epoch;
    int32_t end;           // 0 waiting, 1 done, negative -reason
    int32_t end_err;
    int nrows;
    zn_scan_ap_t rows[ZN_SCAN_MAX];
    int hidden;
    int requests, cancels, resets;
} sc;

int32_t zn_scansvc_request(int passive, uint32_t now_ms, uint32_t *reader, int32_t *err) {
    (void)passive;
    (void)now_ms;
    (void)err;
    sc.requests++;
    if (sc.refuse) {
        return sc.refuse;
    }
    sc.reader = *reader = ++sc.next_reader;
    sc.reader_epoch = sc.epoch;
    sc.end = 0;
    return 0;
}

int32_t zn_scansvc_state(uint32_t reader, uint32_t *table, int32_t *err) {
    if (reader != sc.reader || sc.reader_epoch != sc.epoch) {
        return ZN_SCANSVC_STALE;
    }
    *err = sc.end_err;
    *table = 7;
    return sc.end;
}

void zn_scansvc_cancel(uint32_t reader, uint32_t now_ms) {
    (void)now_ms;
    sc.cancels++;
    if (reader == sc.reader) {
        sc.reader = 0;
    }
}

void zn_scansvc_reset(uint32_t now_ms) {
    (void)now_ms;
    sc.resets++;
    sc.epoch++;
    sc.reader = 0;
    sc.next_reader = 0; // a new service numbers its readers from 1 again
}

int zn_scan_count(uint32_t token) {
    return token == 7 ? sc.nrows : -1;
}
int zn_scan_get(uint32_t token, int index, zn_scan_ap_t *out) {
    if (token != 7 || index < 0 || index >= sc.nrows) {
        return ZN_SCAN_ESTALE;
    }
    *out = sc.rows[index];
    return 0;
}
int zn_scan_hidden(uint32_t token) {
    return token == 7 ? sc.hidden : -1;
}

// ---- the control module ----

static mp_obj_t z_init(void) {
    memset(&sv, 0, sizeof(sv));
    memset(&sc, 0, sizeof(sc));
    sv.system = 1;
    sv.cfg_len = sv.net_len = -1;
    sv.failure = ZWN_FAIL_NONE;
    zwn_init(&rules);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(z_init_obj, z_init);

static mp_obj_t z_attach(mp_obj_t on) {
    zwn_attach(mp_obj_is_true(on) ? &service : NULL);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(z_attach_obj, z_attach);

static mp_obj_t z_reset(void) {
    zwn_reset();
    sv.link = 0;
    sv.net_len = sv.cfg_len = -1;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(z_reset_obj, z_reset);

// Integer knobs by name, one function, so the module stays small.
static mp_obj_t z_set(mp_obj_t name, mp_obj_t value) {
    const char *n = mp_obj_str_get_str(name);
    mp_int_t v = mp_obj_get_int(value);
    if (!strcmp(n, "system")) sv.system = (int)v;
    else if (!strcmp(n, "link")) sv.link = (int)v;
    else if (!strcmp(n, "failure")) sv.failure = (int)v;
    else if (!strcmp(n, "transfers")) sv.transfers = (uint32_t)v;
    else if (!strcmp(n, "power")) sv.power = (int)v;
    else if (!strcmp(n, "time_wait")) sv.time_wait = (uint32_t)v;
    else if (!strcmp(n, "time_id")) sv.time_id = (uint32_t)v; // a new service numbers again
    else if (!strcmp(n, "time_running")) sv.time_running = (int)v;
    else if (!strcmp(n, "scan_refuse")) sc.refuse = (int)v;
    else if (!strcmp(n, "scan_end")) sc.end = (int32_t)v;
    else if (!strcmp(n, "scan_err")) sc.end_err = (int32_t)v;
    else if (!strcmp(n, "scan_hidden")) sc.hidden = (int)v;
    else if (!strcmp(n, "interrupt_partial")) sv.interrupt_partial = (int)v;
    else mp_raise_ValueError(MP_ERROR_TEXT("knob"));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(z_set_obj, z_set);

static mp_obj_t z_get(mp_obj_t name) {
    const char *n = mp_obj_str_get_str(name);
    if (!strcmp(n, "link")) return mp_obj_new_int(sv.link);
    if (!strcmp(n, "joins")) return mp_obj_new_int_from_uint(sv.joins);
    if (!strcmp(n, "transfers")) return mp_obj_new_int_from_uint(sv.transfers);
    if (!strcmp(n, "ended")) return mp_obj_new_int_from_uint(sv.ended);
    if (!strcmp(n, "power")) return mp_obj_new_int(sv.power);
    if (!strcmp(n, "power_calls")) return mp_obj_new_int(sv.power_calls);
    if (!strcmp(n, "time_queries")) return mp_obj_new_int(sv.time_queries);
    if (!strcmp(n, "lock_locks")) return mp_obj_new_int_from_uint(lk_locks);
    if (!strcmp(n, "lock_unlocks")) return mp_obj_new_int_from_uint(lk_unlocks);
    if (!strcmp(n, "lock_depth")) return mp_obj_new_int_from_uint(lk_depth);
    if (!strcmp(n, "lock_max")) return mp_obj_new_int_from_uint(lk_max);
    if (!strcmp(n, "lock_bad")) return mp_obj_new_int_from_uint(lk_bad);
    if (!strcmp(n, "scan_requests")) return mp_obj_new_int(sc.requests);
    if (!strcmp(n, "scan_cancels")) return mp_obj_new_int(sc.cancels);
    if (!strcmp(n, "scan_resets")) return mp_obj_new_int(sc.resets);
    if (!strcmp(n, "configured")) return mp_obj_new_bool(sv.cfg_len >= 0);
    mp_raise_ValueError(MP_ERROR_TEXT("knob"));
}
static MP_DEFINE_CONST_FUN_OBJ_1(z_get_obj, z_get);

// op: 0 interrupt, 1 leave, 2 configure, 3 join; kind 1 OSError, 2 other.
static mp_obj_t z_raise_on(mp_obj_t op, mp_obj_t kind, mp_obj_t err) {
    mp_int_t o = mp_obj_get_int(op);
    if (o < 0 || o > 3) {
        mp_raise_ValueError(MP_ERROR_TEXT("op"));
    }
    sv.raise_kind[o] = (int)mp_obj_get_int(kind);
    sv.raise_errno[o] = (int32_t)mp_obj_get_int(err);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_3(z_raise_on_obj, z_raise_on);

static mp_obj_t z_log(void) {
    mp_obj_t s = mp_obj_new_str(sv.log, sv.log_len);
    sv.log_len = 0;
    sv.log[0] = 0;
    return s;
}
static MP_DEFINE_CONST_FUN_OBJ_0(z_log_obj, z_log);

// The scan script: rows as (ssid bytes, rssi, secured, channel).
static mp_obj_t z_scan_rows(mp_obj_t rows) {
    size_t n;
    mp_obj_t *items;
    mp_obj_list_get(rows, &n, &items);
    sc.nrows = 0;
    for (size_t i = 0; i < n && i < ZN_SCAN_MAX; i++) {
        size_t m;
        mp_obj_t *f;
        mp_obj_tuple_get(items[i], &m, &f);
        mp_buffer_info_t b;
        mp_get_buffer_raise(f[0], &b, MP_BUFFER_READ);
        zn_scan_ap_t *ap = &sc.rows[sc.nrows++];
        memset(ap, 0, sizeof(*ap));
        ap->ssid_len = (uint8_t)b.len;
        memcpy(ap->ssid, b.buf, b.len);
        ap->rssi = (int16_t)mp_obj_get_int(f[1]);
        ap->secured = (uint8_t)mp_obj_get_int(f[2]);
        ap->channel = (uint8_t)mp_obj_get_int(f[3]);
        ap->seen = 1;
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(z_scan_rows_obj, z_scan_rows);

// The time query ends: code, detail, utc, rtt.
static mp_obj_t z_time_end(size_t n, const mp_obj_t *a) {
    (void)n;
    sv.time_code = (uint8_t)mp_obj_get_int(a[0]);
    sv.time_detail = (uint32_t)mp_obj_get_int(a[1]);
    sv.time_utc = (uint32_t)mp_obj_get_int(a[2]);
    sv.time_rtt = (int32_t)mp_obj_get_int(a[3]);
    sv.time_ended = 1;
    sv.time_running = 0;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(z_time_end_obj, 4, 4, z_time_end);

static const mp_rom_map_elem_t zw_globals_table[] = {
    {MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zwtest)},
    {MP_ROM_QSTR(MP_QSTR_init), MP_ROM_PTR(&z_init_obj)},
    {MP_ROM_QSTR(MP_QSTR_attach), MP_ROM_PTR(&z_attach_obj)},
    {MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&z_reset_obj)},
    {MP_ROM_QSTR(MP_QSTR_set), MP_ROM_PTR(&z_set_obj)},
    {MP_ROM_QSTR(MP_QSTR_get), MP_ROM_PTR(&z_get_obj)},
    {MP_ROM_QSTR(MP_QSTR_raise_on), MP_ROM_PTR(&z_raise_on_obj)},
    {MP_ROM_QSTR(MP_QSTR_log), MP_ROM_PTR(&z_log_obj)},
    {MP_ROM_QSTR(MP_QSTR_scan_rows), MP_ROM_PTR(&z_scan_rows_obj)},
    {MP_ROM_QSTR(MP_QSTR_time_end), MP_ROM_PTR(&z_time_end_obj)},
};
static MP_DEFINE_CONST_DICT(zw_globals, zw_globals_table);

const mp_obj_module_t zwtest_module = {
    .base = {&mp_type_module},
    .globals = (mp_obj_dict_t *)&zw_globals,
};
MP_REGISTER_MODULE(MP_QSTR__zwtest, zwtest_module);
