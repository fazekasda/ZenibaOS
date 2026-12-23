// SPDX-License-Identifier: Apache-2.0
//
// The native Settings and time surface (plan row N43). zeniba_wifi_native.h
// describes the three tables behind it and the caller duties. This file
// holds the MicroPython shapes only: the module `zeniba_wifi`, the module
// `zeniba_wifiscan`, the service object with its time query, and the
// exceptions. It keeps no network state of its own, except the Wi-Fi power
// saving choice V1 keeps in the same module and the objects a caller holds.
//
// V1 shapes kept (experiment/netconfig/zeniba_wifi.py, SET03 to SET07;
// experiment/network-service/zeniba_wifiscan.py, zeniba_net.py TimeQuery):
// the summary dict, the trial dict, the status dict, the reconnect result
// tuple, WifiError with `state` and `interrupted`, MalformedError and
// FullError, the Facade, Scanner and Network.
//
// Differences from V1, all on purpose:
// - selected_config() does not exist. It returned the key. The rules hand
//   it to the service's configure call and nowhere else.
// - attach() is zwn_attach() in C: the service is native, not a Python
//   object, and only system code in C binds it.
// - Scanner.start(timeout_ms) checks the range of V1 (1000 to 30000) and
//   then scans for the 8 s of scan.rs, whatever the value; the scan service
//   of N26 has one deadline.
// - join_network(timeout_ms) treats a negative value as the default, and a
//   value over 2^31 - 1 as 2^31 - 1, because the rules take a u32 that
//   stays below half the wrapping clock.
// - Authority. Every app can import this module, which V1 apps could not do
//   with V1's. A guest can call the reads and the Scanner. The calls that change
//   the saved networks (save, select, forget, replace, edit, rekey), the
//   facade() that hands them out, and the calls that change or steer the
//   network (start, poll, reconnect, join_network, cancel_join, disable,
//   forget_network, forget_all, set_power_save) raise WifiError here unless
//   zwn_port_system(), so they are refused with no service attached too. A
//   facade that system code hands an app keeps its own save, select, forget
//   and reconnect, as in V1. The rules check zwn_service_t.system() as well.
//   Service.time_wait_ms, Service.query_time and cancel of a query on the
//   running service raise NetError; a query's result and utc have no caller
//   check. zwn_attach and zwn_reset are C calls that no script can reach.
// - power_save survives zwn_reset (Sleep and USB) and is cleared by zwn_init.
// - NetError is this module's own class. N41 keeps its own static type, so
//   an except clause on one does not catch the other. The pages catch
//   Exception. N45 unifies them when it wires both modules.
// - boot_read does not clear the rules' cache of the last load when the load
//   fails, because the rules table has no such call.

#include <string.h>

#include "py/builtin.h"
#include "py/mphal.h"
#include "py/objexcept.h"
#include "py/runtime.h"

#include "../net/scan.h"
#include "../net/scan_service.h"
#include "zeniba_wifi_native.h"
#include "znet_radio_lifecycle.h"
#if ZNR_RADIO_LIFECYCLE
#include "znet_radio_admission.h"
#endif

// ---- state ----

// R is the table the binding calls: the rules behind a lock (see
// "Serialization" in zeniba_wifi_native.h). real_rules is what the caller of
// zwn_init() gave.
static const zwn_rules_t *R;
static const zwn_rules_t *real_rules;
static zwn_rules_t locked_rules;
static const zwn_service_t *S;
static bool power_save;
// Counts the services the binding has had: zwn_attach() and zwn_reset() each
// start a new one. An object that holds a number of the service (a time
// query, a scanner reader) belongs to one count. After the count moved on the
// number may name something else, so such an object never calls the service
// again: it settles as ended, from what it stored.
static uint32_t service_epoch;

static void zwn_expire_current(void);

// ---- serialization ----
//
// Every call into the rules runs under zwn_port_lock(). Core 0 (the shell
// and the Settings pages) and core 1 (apps, through zeniba_wifi) both reach
// the rules, and a profile edit is a read, a change and a write. The lock is
// recursive: a rule calls the service, and the service never calls back into
// the binding, but a Python call made from a rule's service call would.
// zwn_port_lock() may wait for the other core, so it is never taken with
// interrupts off and never held while guest code runs.
#define LK_R(ret, name, params, args)                                                          \
    static ret lk_##name params {                                                              \
        zwn_port_lock();                                                                       \
        ret r = real_rules->name args;                                                         \
        zwn_port_unlock();                                                                     \
        return r;                                                                              \
    }
#define LK_V(name, params, args)                                                               \
    static void lk_##name params {                                                             \
        zwn_port_lock();                                                                       \
        real_rules->name args;                                                                 \
        zwn_port_unlock();                                                                     \
    }
// N91: the station-changing calls also take station admission
// (znet_radio_admission.h). While a radio transition holds the station, such a
// call is refused at once and changes nothing: the rules are not reached, and
// the refusal is the call's own error (WifiError REFUSED) or outcome. Each call
// that runs holds one count for its duration. Gate 0 expands to the plain wrapper.
// A counted call must not leave by a MicroPython exception: an nlr longjmp would skip
// the leave and leak the count, refusing Settings until the power cycle. The rules
// and service callbacks return codes and run no Python (zwn_port_lock's rule).
#if ZNR_RADIO_LIFECYCLE
#define LK_STATION_R(ret, name, params, args, refused)                                         \
    static ret lk_##name params {                                                              \
        zwn_port_lock();                                                                       \
        ret r;                                                                                 \
        if (znr_adm_settings_enter()) {                                                        \
            r = real_rules->name args;                                                         \
            znr_adm_settings_leave();                                                          \
        } else {                                                                               \
            r = refused;                                                                       \
        }                                                                                      \
        zwn_port_unlock();                                                                     \
        return r;                                                                              \
    }
#define LK_STATION_V(name, params, args, refused)                                              \
    static void lk_##name params {                                                             \
        zwn_port_lock();                                                                       \
        if (znr_adm_settings_enter()) {                                                        \
            real_rules->name args;                                                             \
            znr_adm_settings_leave();                                                          \
        } else {                                                                               \
            refused;                                                                           \
        }                                                                                      \
        zwn_port_unlock();                                                                     \
    }
#else
#define LK_STATION_R(ret, name, params, args, refused) LK_R(ret, name, params, args)
#define LK_STATION_V(name, params, args, refused) LK_V(name, params, args)
#endif
// N92: a committed profile write. The rules change the saved profile, so the radio's
// saved record is updated inside the same admitted call: `after` runs with the call's
// own result r, while the Settings count is held and the port lock is taken, before any
// radio transition can start. A call refused by admission never reaches the rules, so
// the profile and the record both stay as they were. Gate 0 expands to the plain
// wrapper and `after` is not compiled.
#if ZNR_RADIO_LIFECYCLE
#define LK_PROFILE_R(ret, name, params, args, refused, after)                                  \
    static ret lk_##name params {                                                              \
        zwn_port_lock();                                                                       \
        ret r;                                                                                 \
        if (znr_adm_settings_enter()) {                                                        \
            r = real_rules->name args;                                                         \
            after;                                                                             \
            znr_adm_settings_leave();                                                          \
        } else {                                                                               \
            r = refused;                                                                       \
        }                                                                                      \
        zwn_port_unlock();                                                                     \
        return r;                                                                              \
    }
#else
#define LK_PROFILE_R(ret, name, params, args, refused, after) LK_R(ret, name, params, args)
#endif
// N92: the saved record ends with the service it was used with. A new service (attach,
// including the detach at USB handoff) or a reset may follow a USB edit of the profile,
// so the record is dropped and the next join of a saved selection refuses until the
// committed selection is saved again. With the gate at 0 the hook expands to nothing,
// so these are the plain wrappers.
// Attach and reset swap the service under the Settings rules (CTF12). They hold a
// Settings count, so no radio transition overlaps the swap. The caller takes the radio
// down first (znr_lifecycle_quiesce). A radio that still holds the station then was not
// shown to be down: the badge reboots, and the swap does not run.
#if ZNR_RADIO_LIFECYCLE
void znr_port_reboot(void);
static bool swap_enter(void) {
    if (znr_adm_settings_enter()) {
        return true;
    }
    znr_port_reboot();
    return false;
}
#define SWAP_LEAVE() znr_adm_settings_leave()
#else
#define swap_enter() true
#define SWAP_LEAVE() ((void)0)
#endif

static void lk_reset(void) {
    zwn_port_lock();
    if (!swap_enter()) {
        zwn_port_unlock();
        return;
    }
    real_rules->reset();
    ZNR_SAVED_CHANGED();
    ZNR_SAVED_JOIN_DROP();
    SWAP_LEAVE();
    zwn_port_unlock();
}
static void lk_attach(const void *service) {
    zwn_port_lock();
    if (!swap_enter()) {
        zwn_port_unlock();
        return;
    }
    real_rules->attach(service);
    ZNR_SAVED_CHANGED();
    ZNR_SAVED_JOIN_DROP();
    SWAP_LEAVE();
    zwn_port_unlock();
}
LK_V(load, (int current, zwn_summary_t *out), (current, out))
LK_R(int, valid, (int which, const uint8_t *text, size_t len), (which, text, len))
LK_PROFILE_R(int, save, (const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl, int select, zwn_summary_t *out, zwn_err_t *err), (ssid, sl, key, kl, select, out, err), (znr_adm_settings_refuse(err), ZWN_E_WIFI), ZNR_SAVED_EDIT(r, select, ssid, sl, key, kl))
LK_PROFILE_R(int, select, (const uint8_t *ssid, size_t sl, zwn_summary_t *out, zwn_err_t *err), (ssid, sl, out, err), (znr_adm_settings_refuse(err), ZWN_E_WIFI), ZNR_SAVED_SELECT(r, ssid, sl))
LK_PROFILE_R(int, forget, (const uint8_t *ssid, size_t sl, zwn_summary_t *out, zwn_err_t *err), (ssid, sl, out, err), (znr_adm_settings_refuse(err), ZWN_E_WIFI), ZNR_SAVED_CHANGED())
LK_PROFILE_R(int, replace, (const uint8_t *old, size_t ol, const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl, int select, zwn_summary_t *out, zwn_err_t *err), (old, ol, ssid, sl, key, kl, select, out, err), (znr_adm_settings_refuse(err), ZWN_E_WIFI), ZNR_SAVED_EDIT(r, select, ssid, sl, key, kl))
LK_PROFILE_R(int, edit, (const uint8_t *ssid, size_t sl, const uint8_t *new_ssid, size_t nl, const uint8_t *key, size_t kl, zwn_summary_t *out, zwn_err_t *err), (ssid, sl, new_ssid, nl, key, kl, out, err), (znr_adm_settings_refuse(err), ZWN_E_WIFI), ZNR_SAVED_CHANGED())
LK_STATION_R(int, start, (zwn_err_t *err), (err), (znr_adm_settings_refuse(err), ZWN_E_WIFI))
LK_STATION_V(reconnect, (zwn_outcome_t *out), (out), znr_adm_settings_refuse_outcome(out))
LK_R(uint32_t, request, (void), ())
LK_R(int, result, (uint32_t n, zwn_outcome_t *out), (n, out))
#if ZNR_RADIO_LIFECYCLE
// N92: the core 0 poll may finish a join that saves, and its profile write then runs
// under this lock and admission. The pending copy is settled from the trial the poll
// left (znet_saved_join.h). A poll refused by admission never ran: nothing settles.
static int lk_poll(zwn_op_t *op) {
    zwn_port_lock();
    int r = 0;
    if (znr_adm_settings_enter()) {
        r = real_rules->poll(op);
        zwn_trial_t t;
        memset(&t, 0, sizeof t);
        bool have = real_rules->trial(&t) != 0;
        znr_lifecycle_saved_join_settle(have, t.n, t.phase);
        znr_adm_settings_leave();
    }
    zwn_port_unlock();
    return r;
}
// N92: a join that saves keeps the committed record while it runs (its profile write is
// in the poll). When the join starts a trial, the caller's SSID and key become the pending
// copy; a join refused by admission or by the rules starts no trial and changes nothing,
// and a join that replaces a trial drops the earlier copy. A join without save drops it.
static int lk_join_network(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl, int save,
    const uint8_t *replace, size_t rl, int discard, uint32_t timeout_ms, zwn_trial_t *out,
    zwn_err_t *err) {
    zwn_port_lock();
    int r;
    if (znr_adm_settings_enter()) {
        zwn_trial_t before;
        memset(&before, 0, sizeof before);
        bool had = real_rules->trial(&before) != 0;
        r = real_rules->join_network(ssid, sl, key, kl, save, replace, rl, discard, timeout_ms, out, err);
        zwn_trial_t after;
        memset(&after, 0, sizeof after);
        if (real_rules->trial(&after) != 0 && (!had || after.n != before.n)) {
            znr_lifecycle_saved_join_start(save != 0 && r == 0 && after.phase == ZWN_T_JOINING,
                after.n, ssid, sl, key, kl);
        }
        znr_adm_settings_leave();
    } else {
        znr_adm_settings_refuse(err);
        r = ZWN_E_WIFI;
    }
    zwn_port_unlock();
    return r;
}
// N92 follow-up: a cancelled join is a terminal trial, so its pending copy is settled
// here, under the same lock and admission, and never waits for a later poll. A cancel
// refused by admission changes nothing, and the copy stays with its trial.
static int lk_cancel_join(zwn_trial_t *out, zwn_err_t *err) {
    zwn_port_lock();
    int r;
    if (znr_adm_settings_enter()) {
        r = real_rules->cancel_join(out, err);
        zwn_trial_t t;
        memset(&t, 0, sizeof t);
        bool have = real_rules->trial(&t) != 0;
        znr_lifecycle_saved_join_settle(have, t.n, t.phase);
        znr_adm_settings_leave();
    } else {
        znr_adm_settings_refuse(err);
        r = -1;
    }
    zwn_port_unlock();
    return r;
}
#else
LK_STATION_R(int, poll, (zwn_op_t *op), (op), 0)
LK_R(int, join_network, (const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl, int save, const uint8_t *replace, size_t rl, int discard, uint32_t timeout_ms, zwn_trial_t *out, zwn_err_t *err), (ssid, sl, key, kl, save, replace, rl, discard, timeout_ms, out, err))
LK_STATION_R(int, cancel_join, (zwn_trial_t *out, zwn_err_t *err), (out, err), (znr_adm_settings_refuse(err), -1))
#endif
LK_R(int, trial, (zwn_trial_t *out), (out))
LK_PROFILE_R(int, disable, (zwn_disabled_t *out, zwn_err_t *err), (out, err), (znr_adm_settings_refuse(err), ZWN_E_WIFI), ZNR_SAVED_CHANGED())
LK_PROFILE_R(int, forget_network, (const uint8_t *ssid, size_t sl, zwn_forgot_t *out, zwn_err_t *err), (ssid, sl, out, err), (znr_adm_settings_refuse(err), ZWN_E_WIFI), ZNR_SAVED_CHANGED())
LK_PROFILE_R(int, forget_all, (int confirm, zwn_forgot_t *out, zwn_err_t *err), (confirm, out, err), (znr_adm_settings_refuse(err), ZWN_E_WIFI), ZNR_SAVED_CHANGED())
LK_R(int, source, (void), ())

void zwn_init(const zwn_rules_t *rules) {
    real_rules = rules;
    locked_rules = (zwn_rules_t){
        lk_reset, lk_attach, lk_load, lk_valid, lk_save, lk_select, lk_forget, lk_replace, lk_edit,
        lk_start, lk_reconnect, lk_request, lk_result, lk_poll, lk_join_network, lk_cancel_join,
        lk_trial, lk_disable, lk_forget_network, lk_forget_all, lk_source,
    };
    R = &locked_rules;
    S = NULL;
    power_save = false;
    R->reset();
}

void zwn_attach(const zwn_service_t *service) {
    zwn_expire_current();
    service_epoch++;
    S = service;
    R->attach(service);
    if (service != NULL && power_save) {
        service->set_power_save(1);
    }
}

// ---- helpers ----

static mp_obj_t str_obj(const char *s) {
    return mp_obj_new_str(s, strlen(s));
}

static mp_obj_t key_obj(const char *s) {
    return MP_OBJ_NEW_QSTR(qstr_from_str(s));
}

static mp_obj_t bytes_str(const uint8_t *b, size_t n) {
    return mp_obj_new_str((const char *)b, n);
}

static void put(mp_obj_t d, const char *k, mp_obj_t v) {
    mp_obj_dict_store(d, key_obj(k), v);
}

// A str argument as bytes. V1 messages for any other type.
static const uint8_t *text_arg(mp_obj_t o, size_t *n, const char *what) {
    if (!mp_obj_is_str(o)) {
        nlr_raise(mp_obj_new_exception_arg1(&mp_type_ValueError, str_obj(what)));
    }
    return (const uint8_t *)mp_obj_str_get_data(o, n);
}

static const uint8_t *ssid_arg(mp_obj_t o, size_t *n) {
    return text_arg(o, n, "ssid is not a string");
}

static const uint8_t *key_arg(mp_obj_t o, size_t *n) {
    return text_arg(o, n, "key is not a string");
}

// A name that is not a str matches no saved network, as in V1.
static const uint8_t *loose_text(mp_obj_t o, size_t *n) {
    if (!mp_obj_is_str(o)) {
        *n = 0;
        return (const uint8_t *)"";
    }
    return (const uint8_t *)mp_obj_str_get_data(o, n);
}

static void must_be_ready(void) {
    if (R == NULL) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("zeniba_wifi not initialised"));
    }
}

// ---- exceptions ----

MP_DEFINE_EXCEPTION(MalformedError, ValueError)
MP_DEFINE_EXCEPTION(FullError, ValueError)
#ifdef ZWN_NETERROR_FROM_LEGACY
// One NetError for the facade of the apps and this module (N45). The type is
// the one of zeniba_net_legacy.c.
#include "zeniba_net_legacy.h"
#define mp_type_NetError znlg_type_NetError
#else
MP_DEFINE_EXCEPTION(NetError, Exception)
#endif

// WifiError(message, state, interrupted): str() gives the message only.
static void wifi_error_print(const mp_print_t *print, mp_obj_t self, mp_print_kind_t kind) {
    (void)kind;
    mp_obj_exception_t *e = MP_OBJ_TO_PTR(self);
    if (e->args != NULL && e->args->len > 0) {
        mp_obj_print_helper(print, e->args->items[0], PRINT_STR);
    }
}

static void wifi_error_attr(mp_obj_t self, qstr attr, mp_obj_t *dest) {
    if (dest[0] == MP_OBJ_NULL) {
        mp_obj_exception_t *e = MP_OBJ_TO_PTR(self);
        if (e->args != NULL && e->args->len == 3) {
            if (attr == MP_QSTR_state) {
                dest[0] = e->args->items[1];
                return;
            }
            if (attr == MP_QSTR_interrupted) {
                dest[0] = e->args->items[2];
                return;
            }
        }
    }
    mp_obj_exception_attr(self, attr, dest);
}

MP_DEFINE_CONST_OBJ_TYPE(mp_type_WifiError, MP_QSTR_WifiError, MP_TYPE_FLAG_NONE,
    make_new, mp_obj_exception_make_new,
    print, wifi_error_print,
    attr, wifi_error_attr,
    parent, &mp_type_Exception);

static const char *const OUTCOME_NAMES[] = {"joining", "off", "refused", "failed", "expired"};

static MP_NORETURN void raise_wifi(const char *msg, size_t n, unsigned state, uint32_t interrupted) {
    mp_obj_t a[3] = {mp_obj_new_str(msg, n), str_obj(OUTCOME_NAMES[state]), mp_obj_new_int_from_uint(interrupted)};
    nlr_raise(mp_obj_exception_make_new(&mp_type_WifiError, 3, 0, a));
}

static MP_NORETURN void raise_err(const zwn_err_t *e) {
    const mp_obj_type_t *type = &mp_type_ValueError;
    switch (e->kind) {
        case ZWN_E_OS:
            mp_raise_OSError(e->err);
        case ZWN_E_MEMORY:
            mp_raise_msg(&mp_type_MemoryError, NULL);
        case ZWN_E_WIFI:
            raise_wifi(e->text, e->len, ZWN_REFUSED, 0);
        case ZWN_E_MALFORMED:
            type = &mp_type_MalformedError;
            break;
        case ZWN_E_FULL:
            type = &mp_type_FullError;
            break;
        default:
            break;
    }
    nlr_raise(mp_obj_new_exception_arg1(type, mp_obj_new_str(e->text, e->len)));
}

// The message of every refused call but reconnect (join.rs).
static void require_system(void) {
    if (!zwn_port_system()) {
        static const char why[] = "network changes run in system code";
        raise_wifi(why, sizeof(why) - 1, ZWN_REFUSED, 0);
    }
}

// ---- values ----

static const char *const STATE_NAMES[] = {"ok", "absent", "malformed", "unreadable", "unavailable"};
static const char *const MODE_NAMES[] = {"", "once", "saved"};
static const char *const PHASE_NAMES[] = {"joining", "connected", "saved", "connected-not-saved", "failed", "cancelled"};
static const char *const FAIL_NAMES[] = {"timeout", "not-found", "rejected", "no-address", "failed", "radio"};
static const char *const HINTS[] = {
    "No answer from the network in time.",
    "Network not found. It may be out of range or switched off.",
    "The network refused the join. The password may be wrong.",
    "Joined, but the network gave no address.",
    "The join failed.",
    "The radio reported an error.",
};
static const char *const LINK_NAMES[] = {"off", "joining", "up", "lost", "failed"};

static mp_obj_t summary_obj(const zwn_summary_t *s) {
    mp_obj_t d = mp_obj_new_dict(5);
    put(d, "state", str_obj(STATE_NAMES[s->state]));
    put(d, "reason", mp_obj_new_str(s->reason, s->reason_len));
    put(d, "source", s->source == ZWN_SRC_NONE ? mp_const_none : str_obj(s->source == ZWN_SRC_JSON ? "wifi.json" : "wifi.new"));
    put(d, "selected", s->selected == 0xFF ? mp_const_none : bytes_str(s->nets[s->selected].ssid, s->nets[s->selected].len));
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (unsigned i = 0; i < s->count; i++) {
        mp_obj_t n = mp_obj_new_dict(2);
        put(n, "ssid", bytes_str(s->nets[i].ssid, s->nets[i].len));
        put(n, "secured", mp_obj_new_bool(s->nets[i].secured));
        mp_obj_list_append(list, n);
    }
    put(d, "networks", list);
    return d;
}

static mp_obj_t trial_obj(const zwn_trial_t *t) {
    mp_obj_t d = mp_obj_new_dict(8);
    bool failed = t->failure != ZWN_FAIL_NONE;
    put(d, "n", mp_obj_new_int_from_uint(t->n));
    put(d, "mode", str_obj(MODE_NAMES[t->mode]));
    put(d, "ssid", bytes_str(t->ssid, t->ssid_len));
    put(d, "phase", str_obj(PHASE_NAMES[t->phase]));
    put(d, "failure", failed ? str_obj(FAIL_NAMES[t->failure]) : mp_const_none);
    put(d, "hint", str_obj(failed ? HINTS[t->failure] : ""));
    put(d, "reason", mp_obj_new_str(t->reason, t->reason_len));
    put(d, "interrupted", mp_obj_new_int_from_uint(t->interrupted));
    return d;
}

static mp_obj_t outcome_obj(const zwn_outcome_t *o) {
    mp_obj_t a[3] = {str_obj(OUTCOME_NAMES[o->state]), mp_obj_new_int_from_uint(o->interrupted),
        mp_obj_new_str(o->reason, o->reason_len)};
    return mp_obj_new_tuple(3, a);
}

static mp_obj_t op_obj(const zwn_op_t *op) {
    mp_obj_t a[5] = {mp_obj_new_int_from_uint(op->first), mp_obj_new_int_from_uint(op->last),
        str_obj(OUTCOME_NAMES[op->outcome.state]), mp_obj_new_int_from_uint(op->outcome.interrupted),
        mp_obj_new_str(op->outcome.reason, op->outcome.reason_len)};
    return mp_obj_new_tuple(5, a);
}

static mp_obj_t forgot_obj(const zwn_forgot_t *f) {
    mp_obj_t d = mp_obj_new_dict(3);
    put(d, "summary", summary_obj(&f->summary));
    put(d, "disconnected", mp_obj_new_bool(f->disconnected));
    put(d, "interrupted", mp_obj_new_int_from_uint(f->interrupted));
    return d;
}

// ---- the argument table of a call with defaults ----

#define KW(n, ...) \
    static const mp_arg_t allowed[] = {__VA_ARGS__}; \
    mp_arg_val_t a[n]; \
    mp_arg_parse_all(n_args, pos_args, kw_args, MP_ARRAY_SIZE(allowed), allowed, a)

#define ARG_OBJ(name, def) {MP_QSTR_##name, MP_ARG_OBJ, {.u_obj = (def)}}
#define ARG_REQ(name) {MP_QSTR_##name, MP_ARG_REQUIRED | MP_ARG_OBJ, {.u_obj = MP_OBJ_NULL}}

// ---- the profile calls ----

static mp_obj_t zw_load(void) {
    must_be_ready();
    zwn_summary_t s;
    R->load(0, &s);
    return summary_obj(&s);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_load_obj, zw_load);

static mp_obj_t zw_current(void) {
    must_be_ready();
    zwn_summary_t s;
    R->load(1, &s);
    return summary_obj(&s);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_current_obj, zw_current);

static mp_obj_t valid(int which, mp_obj_t o) {
    must_be_ready();
    if (!mp_obj_is_str(o)) {
        return mp_const_false;
    }
    size_t n;
    const char *p = mp_obj_str_get_data(o, &n);
    return mp_obj_new_bool(R->valid(which, (const uint8_t *)p, n));
}
static mp_obj_t zw_valid_ssid(mp_obj_t o) {
    return valid(0, o);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zw_valid_ssid_obj, zw_valid_ssid);
static mp_obj_t zw_valid_key(mp_obj_t o) {
    return valid(1, o);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zw_valid_key_obj, zw_valid_key);

// V1 describe(): counts only, no SSID and no key.
static mp_obj_t dict_get(mp_obj_t d, const char *k) {
    return mp_obj_dict_get(d, key_obj(k));
}

static mp_obj_t zw_describe(size_t n_args, const mp_obj_t *args) {
    must_be_ready();
    mp_obj_t summ = n_args > 0 ? args[0] : mp_const_none;
    if (summ == mp_const_none) {
        summ = zw_current();
    }
    mp_obj_t state = dict_get(summ, "state");
    mp_obj_t reason = dict_get(summ, "reason");
    mp_obj_t nets = dict_get(summ, "networks");
    mp_obj_t selected = dict_get(summ, "selected");
    size_t count = MP_OBJ_SMALL_INT_VALUE(mp_obj_len(nets));
    vstr_t v;
    vstr_init(&v, 96);
    vstr_add_str(&v, "ZenibaOS: Wi-Fi settings ");
    size_t sl;
    const char *st = mp_obj_str_get_data(state, &sl);
    if (strcmp(st, "ok") == 0) {
        vstr_printf(&v, "ok, %u network%s saved, ", (unsigned)count, count == 1 ? "" : "s");
        if (selected == mp_const_none) {
            vstr_add_str(&v, "none selected");
        } else {
            bool secured = false;
            for (size_t i = 0; i < count; i++) {
                mp_obj_t row = mp_obj_subscr(nets, MP_OBJ_NEW_SMALL_INT(i), MP_OBJ_SENTINEL);
                if (mp_obj_equal(dict_get(row, "ssid"), selected)) {
                    secured = mp_obj_is_true(dict_get(row, "secured"));
                    break;
                }
            }
            vstr_printf(&v, "one selected (%s)", secured ? "secured" : "open");
        }
    } else {
        vstr_add_strn(&v, st, sl);
    }
    size_t rl;
    const char *rs = mp_obj_str_get_data(reason, &rl);
    if (rl > 0) {
        vstr_add_str(&v, ": ");
        vstr_add_strn(&v, rs, rl);
    }
    return mp_obj_new_str_from_vstr(&v);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zw_describe_obj, 0, 1, zw_describe);

static mp_obj_t zw_boot_read(size_t n_args, const mp_obj_t *args) {
    must_be_ready();
    mp_obj_t summ = MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        summ = zw_load();
        nlr_pop();
    } else {
        // V1: any Exception (a MemoryError of the summary too) gives an
        // unreadable summary and the boot goes on offline.
        mp_obj_t exc = MP_OBJ_FROM_PTR(nlr.ret_val);
        vstr_t v;
        vstr_init(&v, 48);
        vstr_printf(&v, "boot read failed (%s)", qstr_str(mp_obj_get_type(exc)->name));
        mp_obj_t d = mp_obj_new_dict(5);
        put(d, "state", str_obj("unreadable"));
        put(d, "reason", mp_obj_new_str_from_vstr(&v));
        put(d, "source", mp_const_none);
        put(d, "selected", mp_const_none);
        put(d, "networks", mp_obj_new_list(0, NULL));
        summ = d;
    }
    if (nlr_push(&nlr) == 0) {
        mp_obj_t line = zw_describe(1, &summ);
        if (n_args > 0 && args[0] != mp_const_none) {
            mp_call_function_1(args[0], line);
        } else {
            mp_obj_t pa[1] = {line};
            mp_call_function_n_kw(MP_OBJ_FROM_PTR(&mp_builtin_print_obj), 1, 0, pa);
        }
        nlr_pop();
    }
    // Never raises: the boot goes on offline.
    return summ;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zw_boot_read_obj, 0, 1, zw_boot_read);

static mp_obj_t finish_edit(int rc, const zwn_summary_t *s, const zwn_err_t *e) {
    if (rc != 0) {
        raise_err(e);
    }
    return summary_obj(s);
}

// save, select and forget are shared with the facade, which system code hands
// out, so the check is on the module's own entries.
static mp_obj_t save_call(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    KW(3, ARG_REQ(ssid), ARG_OBJ(key, MP_OBJ_NEW_QSTR(MP_QSTR_)), ARG_OBJ(select, mp_const_true));
    must_be_ready();
    size_t sl, kl;
    const uint8_t *s = ssid_arg(a[0].u_obj, &sl);
    const uint8_t *k = key_arg(a[1].u_obj, &kl);
    zwn_summary_t sum;
    zwn_err_t e;
    int rc = R->save(s, sl, k, kl, mp_obj_is_true(a[2].u_obj), &sum, &e);
    return finish_edit(rc, &sum, &e);
}
static mp_obj_t zw_save(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    require_system();
    return save_call(n_args, pos_args, kw_args);
}
static MP_DEFINE_CONST_FUN_OBJ_KW(zw_save_obj, 1, zw_save);

static mp_obj_t select_call(mp_obj_t ssid) {
    must_be_ready();
    size_t sl = 0;
    const uint8_t *s = NULL;
    if (ssid != mp_const_none) {
        s = loose_text(ssid, &sl);
    }
    zwn_summary_t sum;
    zwn_err_t e;
    // N89: a selection carries no key here, so it leaves no radio record (fail closed).
    // The record is updated inside the admitted call (lk_select).
    int rc = R->select(s, sl, &sum, &e);
    return finish_edit(rc, &sum, &e);
}
static mp_obj_t zw_select(mp_obj_t ssid) {
    require_system();
    return select_call(ssid);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zw_select_obj, zw_select);

static mp_obj_t forget_call(mp_obj_t ssid) {
    must_be_ready();
    size_t sl;
    const uint8_t *s = loose_text(ssid, &sl);
    zwn_summary_t sum;
    zwn_err_t e;
    int rc = R->forget(s, sl, &sum, &e);
    return finish_edit(rc, &sum, &e);
}
static mp_obj_t zw_forget(mp_obj_t ssid) {
    require_system();
    return forget_call(ssid);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zw_forget_obj, zw_forget);

static mp_obj_t zw_replace(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    KW(4, ARG_REQ(old), ARG_REQ(ssid), ARG_OBJ(key, MP_OBJ_NEW_QSTR(MP_QSTR_)), ARG_OBJ(select, mp_const_true));
    require_system();
    must_be_ready();
    size_t ol, sl, kl;
    const uint8_t *s = ssid_arg(a[1].u_obj, &sl);
    const uint8_t *k = key_arg(a[2].u_obj, &kl);
    const uint8_t *o = loose_text(a[0].u_obj, &ol);
    zwn_summary_t sum;
    zwn_err_t e;
    int rc = R->replace(o, ol, s, sl, k, kl, mp_obj_is_true(a[3].u_obj), &sum, &e);
    return finish_edit(rc, &sum, &e);
}
static MP_DEFINE_CONST_FUN_OBJ_KW(zw_replace_obj, 2, zw_replace);

static mp_obj_t zw_edit(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    KW(3, ARG_REQ(ssid), ARG_OBJ(new_ssid, mp_const_none), ARG_OBJ(key, mp_const_none));
    require_system();
    must_be_ready();
    size_t sl, nl = 0, kl = 0;
    const uint8_t *n = NULL, *k = NULL;
    // V1 checks "nothing to change" before the types of the new values.
    if (a[1].u_obj != mp_const_none) {
        n = ssid_arg(a[1].u_obj, &nl);
    }
    if (a[2].u_obj != mp_const_none) {
        k = key_arg(a[2].u_obj, &kl);
    }
    const uint8_t *s = loose_text(a[0].u_obj, &sl);
    zwn_summary_t sum;
    zwn_err_t e;
    int rc = R->edit(s, sl, n, nl, k, kl, &sum, &e);
    return finish_edit(rc, &sum, &e);
}
static MP_DEFINE_CONST_FUN_OBJ_KW(zw_edit_obj, 1, zw_edit);

static mp_obj_t zw_rekey(mp_obj_t ssid, mp_obj_t key) {
    mp_obj_t a[3] = {ssid, mp_const_none, key};
    mp_map_t kw;
    mp_map_init(&kw, 0);
    return zw_edit(3, a, &kw);
}
static MP_DEFINE_CONST_FUN_OBJ_2(zw_rekey_obj, zw_rekey);

// ---- boot, reconnect and the queue ----

static mp_obj_t zw_start(void) {
    require_system();
    must_be_ready();
    zwn_err_t e;
    int rc = R->start(&e);
    if (rc < 0 || rc > 1) {
        raise_err(&e);
    }
    return mp_obj_new_bool(rc == 1);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_start_obj, zw_start);

static mp_obj_t zw_reconnect(void) {
    if (!zwn_port_system()) {
        static const char why[] = "reconnect runs in system code";
        raise_wifi(why, sizeof(why) - 1, ZWN_REFUSED, 0);
    }
    must_be_ready();
    zwn_outcome_t o;
    R->reconnect(&o);
    if (o.state == ZWN_REFUSED || o.state == ZWN_FAILED) {
        raise_wifi(o.reason, o.reason_len, o.state, o.interrupted);
    }
    return outcome_obj(&o);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_reconnect_obj, zw_reconnect);

static mp_obj_t zw_poll(void) {
    require_system();
    must_be_ready();
    zwn_op_t op;
    return R->poll(&op) ? op_obj(&op) : mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_poll_obj, zw_poll);

static mp_obj_t result_of(mp_obj_t n) {
    must_be_ready();
    if (!mp_obj_is_int(n)) {
        mp_raise_ValueError(MP_ERROR_TEXT("no such reconnect request"));
    }
    mp_int_t v = mp_obj_get_int_truncated(n);
    zwn_outcome_t o;
    int rc = v > 0 && v <= 0x7FFFFFFF ? R->result((uint32_t)v, &o) : -1;
    if (rc < 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("no such reconnect request"));
    }
    return rc == 0 ? mp_const_none : outcome_obj(&o);
}

// ---- trials ----

static mp_obj_t trial_or_none(void) {
    must_be_ready();
    zwn_trial_t t;
    return R->trial(&t) ? trial_obj(&t) : mp_const_none;
}

static mp_obj_t zw_join_network(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    KW(6, ARG_REQ(ssid), ARG_OBJ(key, MP_OBJ_NEW_QSTR(MP_QSTR_)), ARG_OBJ(save, mp_const_false),
        ARG_OBJ(replace, mp_const_none), ARG_OBJ(discard_malformed, mp_const_false), ARG_OBJ(timeout_ms, mp_const_none));
    require_system();
    must_be_ready();
    size_t sl, kl, rl = 0;
    const uint8_t *s = ssid_arg(a[0].u_obj, &sl);
    const uint8_t *k = key_arg(a[1].u_obj, &kl);
    const uint8_t *r = NULL;
    if (a[3].u_obj != mp_const_none) {
        r = loose_text(a[3].u_obj, &rl);
    }
    uint32_t timeout = 0;
    if (a[5].u_obj != mp_const_none) {
        mp_int_t v = mp_obj_get_int_truncated(a[5].u_obj);
        timeout = v <= 0 ? 0 : (uint32_t)(v > 0x7FFFFFFF ? 0x7FFFFFFF : v);
    }
    zwn_trial_t t;
    zwn_err_t e;
    int rc = R->join_network(s, sl, k, kl, mp_obj_is_true(a[2].u_obj), r, rl, mp_obj_is_true(a[4].u_obj), timeout, &t, &e);
    if (rc != 0) {
        raise_err(&e);
    }
    return trial_obj(&t);
}
static MP_DEFINE_CONST_FUN_OBJ_KW(zw_join_network_obj, 1, zw_join_network);

static mp_obj_t zw_cancel_join(void) {
    require_system();
    must_be_ready();
    zwn_trial_t t;
    zwn_err_t e;
    int rc = R->cancel_join(&t, &e);
    if (rc < 0) {
        raise_err(&e);
    }
    return rc == 1 ? trial_obj(&t) : mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_cancel_join_obj, zw_cancel_join);

static mp_obj_t zw_trial(void) {
    return trial_or_none();
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_trial_obj, zw_trial);

// ---- off, forget, power ----

static mp_obj_t zw_disable(void) {
    require_system();
    must_be_ready();
    zwn_disabled_t d;
    zwn_err_t e;
    if (R->disable(&d, &e) != 0) {
        raise_err(&e);
    }
    mp_obj_t o = mp_obj_new_dict(3);
    put(o, "interrupted", mp_obj_new_int_from_uint(d.interrupted));
    put(o, "saved", mp_obj_new_bool(d.saved));
    put(o, "reason", mp_obj_new_str(d.reason, d.reason_len));
    return o;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_disable_obj, zw_disable);

static mp_obj_t zw_forget_network(mp_obj_t ssid) {
    require_system();
    must_be_ready();
    size_t sl;
    const uint8_t *s = loose_text(ssid, &sl);
    zwn_forgot_t f;
    zwn_err_t e;
    if (R->forget_network(s, sl, &f, &e) != 0) {
        raise_err(&e);
    }
    return forgot_obj(&f);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zw_forget_network_obj, zw_forget_network);

static mp_obj_t zw_forget_all(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    KW(1, ARG_OBJ(confirm, mp_const_false));
    require_system();
    must_be_ready();
    zwn_forgot_t f;
    zwn_err_t e;
    // V1: only the value True confirms.
    if (R->forget_all(a[0].u_obj == mp_const_true, &f, &e) != 0) {
        raise_err(&e);
    }
    return forgot_obj(&f);
}
static MP_DEFINE_CONST_FUN_OBJ_KW(zw_forget_all_obj, 0, zw_forget_all);

static mp_obj_t zw_set_power_save(mp_obj_t on) {
    require_system();
    power_save = mp_obj_is_true(on);
    if (S != NULL) {
        S->set_power_save(power_save);
    }
    return mp_obj_new_bool(power_save);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zw_set_power_save_obj, zw_set_power_save);

static mp_obj_t zw_power_save(void) {
    return mp_obj_new_bool(power_save);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_power_save_obj, zw_power_save);

static mp_obj_t zw_status(void) {
    must_be_ready();
    zwn_summary_t sum;
    R->load(1, &sum);
    mp_obj_t d = mp_obj_new_dict(14);
    put(d, "link", str_obj("off"));
    put(d, "ssid", mp_const_none);
    put(d, "target", mp_const_none);
    put(d, "source", mp_const_none);
    put(d, "selected", sum.selected == 0xFF ? mp_const_none : bytes_str(sum.nets[sum.selected].ssid, sum.nets[sum.selected].len));
    put(d, "settings", str_obj(STATE_NAMES[sum.state]));
    put(d, "rssi", mp_const_none);
    put(d, "ip", mp_const_none);
    put(d, "transfers", MP_OBJ_NEW_SMALL_INT(0));
    put(d, "failure", mp_const_none);
    put(d, "hint", str_obj(""));
    put(d, "power_save", mp_obj_new_bool(power_save));
    put(d, "trial", trial_or_none());
    if (S == NULL) {
        return d;
    }
    int link = S->link();
    uint8_t buf[ZWN_SSID_MAX];
    int n = S->network(buf, sizeof(buf));
    mp_obj_t net = n < 0 ? mp_const_none : bytes_str(buf, (size_t)n);
    put(d, "link", str_obj(LINK_NAMES[link]));
    if (link == 2) {
        int32_t rssi = 0;
        uint32_t ip = 0;
        put(d, "ssid", net);
        if (S->details(&rssi, &ip)) {
            put(d, "rssi", mp_obj_new_int(rssi));
            vstr_t v;
            vstr_init(&v, 16);
            vstr_printf(&v, "%u.%u.%u.%u", (unsigned)(ip >> 24), (unsigned)(ip >> 16 & 255), (unsigned)(ip >> 8 & 255), (unsigned)(ip & 255));
            put(d, "ip", mp_obj_new_str_from_vstr(&v));
        }
    } else if (link != 0) {
        put(d, "target", net);
    }
    int source = R->source();
    if (n >= 0 && link != 0 && source != ZWN_SOURCE_NONE) {
        static const char *const names[] = {"", "saved", "once", "trial"};
        put(d, "source", str_obj(names[source]));
    }
    put(d, "transfers", mp_obj_new_int_from_uint(S->live_transfers()));
    if (link == 4) {
        int f = S->failure();
        f = f == ZWN_FAIL_NONE ? ZWN_FAIL_JOIN : f;
        put(d, "failure", str_obj(FAIL_NAMES[f]));
        put(d, "hint", str_obj(HINTS[f]));
    }
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_status_obj, zw_status);

// ---- the guest facade ----

static mp_obj_t fa_saved(mp_obj_t self) {
    (void)self;
    return zw_current();
}
static MP_DEFINE_CONST_FUN_OBJ_1(fa_saved_obj, fa_saved);
static mp_obj_t fa_reload(mp_obj_t self) {
    (void)self;
    return zw_load();
}
static MP_DEFINE_CONST_FUN_OBJ_1(fa_reload_obj, fa_reload);
static mp_obj_t fa_save(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    return save_call(n_args - 1, pos_args + 1, kw_args);
}
static MP_DEFINE_CONST_FUN_OBJ_KW(fa_save_obj, 2, fa_save);
static mp_obj_t fa_select(mp_obj_t self, mp_obj_t ssid) {
    (void)self;
    return select_call(ssid);
}
static MP_DEFINE_CONST_FUN_OBJ_2(fa_select_obj, fa_select);
static mp_obj_t fa_forget(mp_obj_t self, mp_obj_t ssid) {
    (void)self;
    return forget_call(ssid);
}
static MP_DEFINE_CONST_FUN_OBJ_2(fa_forget_obj, fa_forget);
static mp_obj_t fa_reconnect(mp_obj_t self) {
    (void)self;
    must_be_ready();
    return mp_obj_new_int_from_uint(R->request());
}
static MP_DEFINE_CONST_FUN_OBJ_1(fa_reconnect_obj, fa_reconnect);
static mp_obj_t fa_result(mp_obj_t self, mp_obj_t n) {
    (void)self;
    return result_of(n);
}
static MP_DEFINE_CONST_FUN_OBJ_2(fa_result_obj, fa_result);
static mp_obj_t fa_link(mp_obj_t self) {
    (void)self;
    return str_obj(S == NULL ? "off" : LINK_NAMES[S->link()]);
}
static MP_DEFINE_CONST_FUN_OBJ_1(fa_link_obj, fa_link);

static const mp_rom_map_elem_t facade_locals_table[] = {
    {MP_ROM_QSTR(MP_QSTR_saved), MP_ROM_PTR(&fa_saved_obj)},
    {MP_ROM_QSTR(MP_QSTR_reload), MP_ROM_PTR(&fa_reload_obj)},
    {MP_ROM_QSTR(MP_QSTR_save), MP_ROM_PTR(&fa_save_obj)},
    {MP_ROM_QSTR(MP_QSTR_select), MP_ROM_PTR(&fa_select_obj)},
    {MP_ROM_QSTR(MP_QSTR_forget), MP_ROM_PTR(&fa_forget_obj)},
    {MP_ROM_QSTR(MP_QSTR_reconnect), MP_ROM_PTR(&fa_reconnect_obj)},
    {MP_ROM_QSTR(MP_QSTR_result), MP_ROM_PTR(&fa_result_obj)},
    {MP_ROM_QSTR(MP_QSTR_link), MP_ROM_PTR(&fa_link_obj)},
};
static MP_DEFINE_CONST_DICT(facade_locals, facade_locals_table);
MP_DEFINE_CONST_OBJ_TYPE(zwn_facade_type, MP_QSTR_Facade, MP_TYPE_FLAG_NONE, locals_dict, &facade_locals);
static const mp_obj_base_t facade_obj = {&zwn_facade_type};

static mp_obj_t zw_facade(void) {
    require_system();
    return MP_OBJ_FROM_PTR(&facade_obj);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_facade_obj, zw_facade);

// ---- the service object and the time query ----

typedef struct {
    mp_obj_base_t base;
    uint32_t id;
    bool ended;
    bool expired;
    uint8_t code;
    uint32_t detail;
    int32_t rtt;
    uint32_t ignored;
    uint32_t epoch; // service_epoch at the start of the query
} time_query_t;

// The last query, a GC root so that a new query can mark it expired.
MP_REGISTER_ROOT_POINTER(mp_obj_t zwn_current_query);
#define current_query ((time_query_t *)MP_STATE_VM(zwn_current_query))
extern const mp_obj_type_t zwn_time_query_type;

static void query_settle(time_query_t *q) {
    if (q->ended) {
        return;
    }
    if (S == NULL || q->epoch != service_epoch) {
        // Another service (or none) holds the number now. The query ended
        // with the one it ran on, as V1's ERR_SHUTDOWN, and is expired.
        q->ended = true;
        q->expired = true;
        q->code = 16;
        q->detail = 0;
        q->rtt = -1;
        return;
    }
    if (S->time_result(q->id, &q->code, &q->detail)) {
        q->ended = true;
        int32_t rtt = -1;
        if (S->time_rtt(q->id, &rtt)) {
            q->rtt = rtt;
        }
    }
}

static MP_NORETURN void net_error(const char *text);

static mp_obj_t tq_result(mp_obj_t self) {
    time_query_t *q = MP_OBJ_TO_PTR(self);
    query_settle(q);
    if (!q->ended) {
        return mp_const_none;
    }
    mp_obj_t a[2] = {MP_OBJ_NEW_SMALL_INT(q->code), mp_obj_new_int_from_uint(q->detail)};
    return mp_obj_new_tuple(2, a);
}
static MP_DEFINE_CONST_FUN_OBJ_1(tq_result_obj, tq_result);

static mp_obj_t tq_utc(mp_obj_t self) {
    time_query_t *q = MP_OBJ_TO_PTR(self);
    query_settle(q);
    uint32_t secs;
    if (!q->ended || q->code != 0 || q->expired || S == NULL || q->epoch != service_epoch || !S->time_utc(q->id, &secs)) {
        return mp_const_none;
    }
    return mp_obj_new_int_from_uint(secs);
}
static MP_DEFINE_CONST_FUN_OBJ_1(tq_utc_obj, tq_utc);

static mp_obj_t tq_cancel(mp_obj_t self) {
    time_query_t *q = MP_OBJ_TO_PTR(self);
    if (S == NULL || q->epoch != service_epoch) {
        // Detached: zwn_reset ended every query, and the page's cleanup of a
        // query it still holds must not raise. Nothing is left to cancel.
        return mp_const_none;
    }
    if (!S->system()) {
        net_error("system code only");
    }
    query_settle(q);
    if (!q->ended) {
        S->time_cancel(q->id);
        query_settle(q);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(tq_cancel_obj, tq_cancel);

static const mp_rom_map_elem_t tq_locals_table[] = {
    {MP_ROM_QSTR(MP_QSTR_result), MP_ROM_PTR(&tq_result_obj)},
    {MP_ROM_QSTR(MP_QSTR_utc), MP_ROM_PTR(&tq_utc_obj)},
    {MP_ROM_QSTR(MP_QSTR_cancel), MP_ROM_PTR(&tq_cancel_obj)},
};
static MP_DEFINE_CONST_DICT(tq_locals, tq_locals_table);

static void tq_attr(mp_obj_t self, qstr attr, mp_obj_t *dest) {
    if (dest[0] != MP_OBJ_NULL) {
        return;
    }
    time_query_t *q = MP_OBJ_TO_PTR(self);
    query_settle(q);
    if (attr == MP_QSTR_rtt_ms) {
        dest[0] = mp_obj_new_int(q->ended ? q->rtt : -1);
    } else if (attr == MP_QSTR_ignored) {
        uint32_t n = 0;
        if (S != NULL && q->epoch == service_epoch) {
            S->time_ignored(q->id, &n);
        }
        dest[0] = mp_obj_new_int_from_uint(n);
    } else if (attr == MP_QSTR_expired) {
        dest[0] = mp_obj_new_bool(q->expired);
    } else if (attr == MP_QSTR_code) {
        dest[0] = MP_OBJ_NEW_SMALL_INT(q->ended ? q->code : -1);
    } else if (attr == MP_QSTR_detail) {
        dest[0] = mp_obj_new_int_from_uint(q->ended ? q->detail : 0);
    } else {
        dest[1] = MP_OBJ_SENTINEL; // not a field: the methods in locals_dict
    }
}

MP_DEFINE_CONST_OBJ_TYPE(zwn_time_query_type, MP_QSTR_TimeQuery, MP_TYPE_FLAG_NONE,
    attr, tq_attr, locals_dict, &tq_locals);

static MP_NORETURN void net_error(const char *text) {
    nlr_raise(mp_obj_new_exception_arg1(&mp_type_NetError, str_obj(text)));
}

static mp_obj_t sv_time_wait_ms(mp_obj_t self) {
    (void)self;
    if (!zwn_port_system()) {
        net_error("system code only");
    }
    return S == NULL ? MP_OBJ_NEW_SMALL_INT(0) : mp_obj_new_int_from_uint(S->time_wait_ms());
}
static MP_DEFINE_CONST_FUN_OBJ_1(sv_time_wait_ms_obj, sv_time_wait_ms);

static mp_obj_t sv_query_time(size_t n_args, const mp_obj_t *args) {
    if (S == NULL) {
        net_error("no network service attached");
    }
    if (!S->system()) {
        net_error("system code only");
    }
    mp_int_t port = n_args > 2 ? mp_obj_get_int(args[2]) : 123;
    if (!mp_obj_is_str(args[1])) {
        mp_raise_ValueError(MP_ERROR_TEXT("host"));
    }
    size_t n;
    const char *host = mp_obj_str_get_data(args[1], &n);
    char lower[256];
    if (n == 0 || n >= sizeof(lower)) {
        mp_raise_ValueError(MP_ERROR_TEXT("host"));
    }
    for (size_t i = 0; i < n; i++) {
        lower[i] = host[i] >= 'A' && host[i] <= 'Z' ? host[i] + 32 : host[i];
    }
    if (port <= 0 || port > 65535) {
        mp_raise_ValueError(MP_ERROR_TEXT("port"));
    }
    // Allocate first: if it fails nothing was started, so no query is left
    // running that no object can settle.
    time_query_t *q = mp_obj_malloc(time_query_t, &zwn_time_query_type);
    q->ended = false;
    q->expired = false;
    q->rtt = -1;
    q->code = 0;
    q->detail = 0;
    q->ignored = 0;
    q->epoch = service_epoch;
    uint32_t id = 0, wait = 0;
    switch (S->time_query(lower, n, (uint16_t)port, &id, &wait)) {
        case 0:
            break;
        case 1:
            mp_raise_ValueError(MP_ERROR_TEXT("host"));
        case 2:
            net_error("a time query is running");
        default:
            net_error("too soon after the last time query");
    }
    q->id = id;
    if (current_query != NULL) {
        current_query->expired = true;
    }
    MP_STATE_VM(zwn_current_query) = MP_OBJ_FROM_PTR(q);
    return MP_OBJ_FROM_PTR(q);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sv_query_time_obj, 2, 3, sv_query_time);

static const mp_rom_map_elem_t service_locals_table[] = {
    {MP_ROM_QSTR(MP_QSTR_time_wait_ms), MP_ROM_PTR(&sv_time_wait_ms_obj)},
    {MP_ROM_QSTR(MP_QSTR_query_time), MP_ROM_PTR(&sv_query_time_obj)},
};
static MP_DEFINE_CONST_DICT(service_locals, service_locals_table);
MP_DEFINE_CONST_OBJ_TYPE(zwn_service_type, MP_QSTR_Service, MP_TYPE_FLAG_NONE, locals_dict, &service_locals);
static const mp_obj_base_t service_obj = {&zwn_service_type};

static void zwn_expire_current(void) {
    if (current_query == NULL) {
        return;
    }
    query_settle(current_query);
    if (!current_query->ended) {
        current_query->ended = true;
        current_query->code = 16;
        current_query->detail = 0;
        current_query->rtt = -1;
    }
    current_query->expired = true;
}

// ---- the module zeniba_wifi ----

#define FN(name) {MP_ROM_QSTR(MP_QSTR_##name), MP_ROM_PTR(&zw_##name##_obj)}
#define INT(name, v) {MP_ROM_QSTR(MP_QSTR_##name), MP_ROM_INT(v)}
#define STR(name, v) {MP_ROM_QSTR(MP_QSTR_##name), MP_ROM_QSTR(MP_QSTR_##v)}

static const mp_rom_map_elem_t wifi_globals_table[] = {
    {MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR_zeniba_wifi)},
    FN(load), FN(current), FN(describe), FN(boot_read), FN(valid_ssid), FN(valid_key),
    FN(save), FN(select), FN(forget), FN(replace), FN(edit), FN(rekey),
    FN(start), FN(reconnect), FN(poll),
    FN(join_network), FN(cancel_join), FN(trial),
    FN(disable), FN(forget_network), FN(forget_all),
    FN(set_power_save), FN(power_save), FN(status), FN(facade),
    {MP_ROM_QSTR(MP_QSTR_WifiError), MP_ROM_PTR(&mp_type_WifiError)},
    {MP_ROM_QSTR(MP_QSTR_MalformedError), MP_ROM_PTR(&mp_type_MalformedError)},
    {MP_ROM_QSTR(MP_QSTR_FullError), MP_ROM_PTR(&mp_type_FullError)},
    {MP_ROM_QSTR(MP_QSTR_NetError), MP_ROM_PTR(&mp_type_NetError)},
    {MP_ROM_QSTR(MP_QSTR_svc), MP_ROM_PTR(&service_obj)},
    STR(OK, ok), STR(ABSENT, absent), STR(MALFORMED, malformed), STR(UNREADABLE, unreadable),
    STR(UNAVAILABLE, unavailable),
    STR(JOINING, joining), STR(OFF, off), STR(REFUSED, refused), STR(FAILED, failed), STR(EXPIRED, expired),
    STR(SAVED, saved), STR(ONCE, once), STR(TRIAL, trial),
    STR(T_JOINING, joining), STR(T_CONNECTED, connected), STR(T_SAVED, saved),
    {MP_ROM_QSTR(MP_QSTR_T_NOT_SAVED), MP_ROM_QSTR(MP_QSTR_connected_hyphen_not_hyphen_saved)},
    STR(T_FAILED, failed), STR(T_CANCELLED, cancelled),
    INT(HISTORY, 4), INT(LINK_RECONNECT, 5), INT(MAX_NETWORKS, 4), INT(SSID_MAX, 32),
    INT(KEY_MIN, 8), INT(KEY_MAX, 63), INT(MAX_BYTES, 2048),
};
static MP_DEFINE_CONST_DICT(wifi_globals, wifi_globals_table);

const mp_obj_module_t zeniba_wifi_module = {
    .base = {&mp_type_module},
    .globals = (mp_obj_dict_t *)&wifi_globals,
};
MP_REGISTER_MODULE(MP_QSTR_zeniba_wifi, zeniba_wifi_module);

// ---- the module zeniba_wifiscan ----

static const char *const SCAN_STATES[] = {"idle", "scanning", "done", "failed"};
enum { SC_IDLE, SC_SCANNING, SC_DONE, SC_FAILED };
static const char *const SCAN_REASONS[] = {"busy", "joining", "radio", "timeout", "cancelled", "lost", "error"};
enum { RS_BUSY, RS_JOINING, RS_RADIO, RS_TIMEOUT, RS_CANCELLED, RS_LOST, RS_ERROR, RS_NONE = 0xFF };

typedef struct {
    mp_obj_base_t base;
    uint32_t reader;
    uint32_t epoch; // service_epoch when the reader was handed out
    uint8_t state;
    uint8_t reason;
    int32_t err;
    uint32_t hidden;
    mp_obj_t networks;
} scanner_t;

typedef struct {
    mp_obj_base_t base;
    mp_obj_t ssid;
    int rssi;
    bool secured;
    int channel;
} network_t;

static mp_obj_t display_name_of(const uint8_t *s, size_t n) {
    vstr_t v;
    vstr_init(&v, n);
    for (size_t i = 0; i < n; i++) {
        if (s[i] >= 0x20 && s[i] < 0x7F && s[i] != 0x5C) {
            vstr_add_byte(&v, s[i]);
        } else {
            vstr_printf(&v, "\\x%02x", s[i]);
        }
    }
    return mp_obj_new_str_from_vstr(&v);
}

static mp_obj_t ws_display_name(mp_obj_t ssid) {
    mp_buffer_info_t b;
    mp_get_buffer_raise(ssid, &b, MP_BUFFER_READ);
    return display_name_of(b.buf, b.len);
}
static MP_DEFINE_CONST_FUN_OBJ_1(ws_display_name_obj, ws_display_name);

static void network_attr(mp_obj_t self, qstr attr, mp_obj_t *dest) {
    if (dest[0] != MP_OBJ_NULL) {
        return;
    }
    network_t *n = MP_OBJ_TO_PTR(self);
    if (attr == MP_QSTR_ssid) {
        dest[0] = n->ssid;
    } else if (attr == MP_QSTR_name) {
        mp_buffer_info_t b;
        mp_get_buffer_raise(n->ssid, &b, MP_BUFFER_READ);
        dest[0] = display_name_of(b.buf, b.len);
    } else if (attr == MP_QSTR_rssi) {
        dest[0] = MP_OBJ_NEW_SMALL_INT(n->rssi);
    } else if (attr == MP_QSTR_secured) {
        dest[0] = mp_obj_new_bool(n->secured);
    } else if (attr == MP_QSTR_label) {
        dest[0] = str_obj(n->secured ? "secured" : "open");
    } else if (attr == MP_QSTR_channel) {
        dest[0] = MP_OBJ_NEW_SMALL_INT(n->channel);
    }
}

static MP_DEFINE_CONST_OBJ_TYPE(zwn_network_type, MP_QSTR_Network, MP_TYPE_FLAG_NONE, attr, network_attr);

static mp_obj_t scanner_make_new(const mp_obj_type_t *type, size_t n_args, size_t n_kw, const mp_obj_t *args) {
    (void)n_args;
    (void)n_kw;
    (void)args;
    scanner_t *s = mp_obj_malloc(scanner_t, type);
    s->reader = 0;
    s->state = SC_IDLE;
    s->reason = RS_NONE;
    s->err = 0;
    s->hidden = 0;
    s->networks = mp_obj_new_list(0, NULL);
    return MP_OBJ_FROM_PTR(s);
}

static bool scan_fail(scanner_t *s, unsigned reason) {
    s->state = SC_FAILED;
    s->reason = (uint8_t)reason;
    s->reader = 0;
    return false;
}

static mp_obj_t sc_start(size_t n_args, const mp_obj_t *args) {
    scanner_t *s = MP_OBJ_TO_PTR(args[0]);
    if (s->state == SC_SCANNING) {
        return mp_const_false;
    }
    mp_int_t timeout = n_args > 1 ? mp_obj_get_int(args[1]) : 8000;
    if (timeout < 1000 || timeout > 30000) {
        mp_raise_ValueError(MP_ERROR_TEXT("timeout"));
    }
    s->networks = mp_obj_new_list(0, NULL);
    s->hidden = 0;
    s->reason = RS_NONE;
    s->err = 0;
    uint32_t reader = 0;
    int32_t err = 0;
    int32_t rc = zn_scansvc_request(0, mp_hal_ticks_ms(), &reader, &err);
    if (rc != 0) {
        switch (rc) {
            case ZN_SCANSVC_JOINING:
                return mp_obj_new_bool(scan_fail(s, RS_JOINING));
            case ZN_SCANSVC_AP:
                return mp_obj_new_bool(scan_fail(s, RS_RADIO));
            case ZN_SCANSVC_BUSY:
            case ZN_SCANSVC_FULL:
                return mp_obj_new_bool(scan_fail(s, RS_BUSY));
            default:
                return mp_obj_new_bool(scan_fail(s, RS_ERROR));
        }
    }
    s->reader = reader;
    s->epoch = service_epoch;
    s->state = SC_SCANNING;
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sc_start_obj, 1, 2, sc_start);

static unsigned scan_reason_of(int32_t st, int32_t err, scanner_t *s) {
    switch (-st) {
        case ZN_SCANSVC_BUSY:
            return RS_BUSY;
        case ZN_SCANSVC_JOINING:
            return RS_JOINING;
        case ZN_SCANSVC_RADIO:
            s->err = err;
            return RS_RADIO;
        case ZN_SCANSVC_TIMEOUT:
            return RS_TIMEOUT;
        case ZN_SCANSVC_CANCELLED:
        case -ZN_SCANSVC_STALE:
            return RS_CANCELLED;
        case ZN_SCANSVC_LOST:
            return RS_LOST;
        default:
            return RS_ERROR;
    }
}

static void scan_collect(scanner_t *s, uint32_t table) {
    mp_obj_t list = mp_obj_new_list(0, NULL);
    int count = zn_scan_count(table);
    for (int i = 0; i < count; i++) {
        zn_scan_ap_t ap;
        if (zn_scan_get(table, i, &ap) != 0) {
            continue;
        }
        network_t *n = mp_obj_malloc(network_t, &zwn_network_type);
        n->ssid = mp_obj_new_bytes(ap.ssid, ap.ssid_len);
        n->rssi = ap.rssi;
        n->secured = ap.secured != 0;
        n->channel = ap.channel;
        mp_obj_list_append(list, MP_OBJ_FROM_PTR(n));
    }
    s->networks = list;
    int hidden = zn_scan_hidden(table);
    s->hidden = hidden < 0 ? 0 : (uint32_t)hidden;
}

static mp_obj_t sc_poll(mp_obj_t self) {
    scanner_t *s = MP_OBJ_TO_PTR(self);
    if (s->state != SC_SCANNING) {
        return str_obj(SCAN_STATES[s->state]);
    }
    if (s->epoch != service_epoch) {
        // The scan service was reset under this reader, which ended it as
        // cancelled. Its number may name another reader now: never ask for
        // it or cancel it.
        s->reader = 0;
        scan_fail(s, RS_CANCELLED);
        return str_obj("failed");
    }
    uint32_t table = 0;
    int32_t err = 0;
    int32_t st = zn_scansvc_state(s->reader, &table, &err);
    if (st == ZN_SCANSVC_WAITING) {
        return str_obj("scanning");
    }
    if (st == ZN_SCANSVC_DONE) {
        scan_collect(s, table);
        zn_scansvc_cancel(s->reader, mp_hal_ticks_ms());
        s->reader = 0;
        s->state = SC_DONE;
        return str_obj("done");
    }
    unsigned reason = scan_reason_of(st, err, s);
    zn_scansvc_cancel(s->reader, mp_hal_ticks_ms());
    scan_fail(s, reason);
    return str_obj("failed");
}
static MP_DEFINE_CONST_FUN_OBJ_1(sc_poll_obj, sc_poll);

static mp_obj_t sc_cancel(mp_obj_t self) {
    scanner_t *s = MP_OBJ_TO_PTR(self);
    if (s->reader != 0) {
        if (s->epoch == service_epoch) {
            zn_scansvc_cancel(s->reader, mp_hal_ticks_ms());
        }
        s->reader = 0;
    }
    if (s->state == SC_SCANNING) {
        scan_fail(s, RS_CANCELLED);
    }
    s->networks = mp_obj_new_list(0, NULL);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(sc_cancel_obj, sc_cancel);

static mp_obj_t sc_results(size_t n_args, const mp_obj_t *args) {
    scanner_t *s = MP_OBJ_TO_PTR(args[0]);
    if (n_args < 2 || args[1] == mp_const_none) {
        return s->networks;
    }
    size_t len;
    mp_obj_t *items;
    mp_obj_list_get(s->networks, &len, &items);
    mp_int_t limit = mp_obj_get_int(args[1]);
    size_t n = limit < 0 ? (len > (size_t)-limit ? len - (size_t)-limit : 0) : (size_t)limit < len ? (size_t)limit : len;
    return mp_obj_new_list(n, items);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sc_results_obj, 1, 2, sc_results);

static void scanner_attr(mp_obj_t self, qstr attr, mp_obj_t *dest) {
    if (dest[0] != MP_OBJ_NULL) {
        return;
    }
    scanner_t *s = MP_OBJ_TO_PTR(self);
    if (attr == MP_QSTR_state) {
        dest[0] = str_obj(SCAN_STATES[s->state]);
    } else if (attr == MP_QSTR_reason) {
        dest[0] = s->reason == RS_NONE ? mp_const_none : str_obj(SCAN_REASONS[s->reason]);
    } else if (attr == MP_QSTR_networks) {
        dest[0] = s->networks;
    } else if (attr == MP_QSTR_hidden) {
        dest[0] = mp_obj_new_int_from_uint(s->hidden);
    } else if (attr == MP_QSTR_errno) {
        dest[0] = s->err == 0 ? mp_const_none : MP_OBJ_NEW_SMALL_INT(s->err);
    } else {
        dest[1] = MP_OBJ_SENTINEL; // not a field: the methods in locals_dict
    }
}

static const mp_rom_map_elem_t scanner_locals_table[] = {
    {MP_ROM_QSTR(MP_QSTR_start), MP_ROM_PTR(&sc_start_obj)},
    {MP_ROM_QSTR(MP_QSTR_poll), MP_ROM_PTR(&sc_poll_obj)},
    {MP_ROM_QSTR(MP_QSTR_cancel), MP_ROM_PTR(&sc_cancel_obj)},
    {MP_ROM_QSTR(MP_QSTR_results), MP_ROM_PTR(&sc_results_obj)},
};
static MP_DEFINE_CONST_DICT(scanner_locals, scanner_locals_table);
static MP_DEFINE_CONST_OBJ_TYPE(zwn_scanner_type, MP_QSTR_Scanner, MP_TYPE_FLAG_NONE,
    make_new, scanner_make_new, attr, scanner_attr, locals_dict, &scanner_locals);

static const mp_rom_map_elem_t scan_globals_table[] = {
    {MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR_zeniba_wifiscan)},
    {MP_ROM_QSTR(MP_QSTR_Scanner), MP_ROM_PTR(&zwn_scanner_type)},
    {MP_ROM_QSTR(MP_QSTR_Network), MP_ROM_PTR(&zwn_network_type)},
    {MP_ROM_QSTR(MP_QSTR_display_name), MP_ROM_PTR(&ws_display_name_obj)},
    STR(IDLE, idle), STR(SCANNING, scanning), STR(DONE, done), STR(FAILED, failed),
    STR(R_BUSY, busy), STR(R_JOINING, joining), STR(R_RADIO, radio), STR(R_TIMEOUT, timeout),
    STR(R_CANCELLED, cancelled), STR(R_LOST, lost), STR(R_ERROR, error),
    INT(DEFAULT_TIMEOUT_MS, 8000),
};
static MP_DEFINE_CONST_DICT(scan_globals, scan_globals_table);

const mp_obj_module_t zeniba_wifiscan_module = {
    .base = {&mp_type_module},
    .globals = (mp_obj_dict_t *)&scan_globals,
};
MP_REGISTER_MODULE(MP_QSTR_zeniba_wifiscan, zeniba_wifiscan_module);

// ---- reset ----

void zwn_reset(void) {
    // Readers first: a reader of the old VM must not keep a table. The scan
    // service ends every reader as cancelled and restores the station.
    zn_scansvc_reset(mp_hal_ticks_ms());
    // A query the quiescent service already ended keeps that end (V1:
    // ERR_SHUTDOWN). One still running ends as cancelled, and one the
    // service cannot end is closed here, so no holder waits for it.
    if (current_query != NULL) {
        query_settle(current_query);
        if (!current_query->ended && S != NULL) {
            S->time_cancel(current_query->id);
            query_settle(current_query);
        }
        if (!current_query->ended) {
            current_query->ended = true;
            current_query->code = 16;
            current_query->detail = 0;
            current_query->rtt = -1;
        }
    }
    MP_STATE_VM(zwn_current_query) = MP_OBJ_NULL;
    service_epoch++;
    S = NULL;
    // power_save stays: it is a wearer choice that Sleep and USB resets keep
    // (V1 `_s["psave"]`). zwn_init, the boot, clears it. The next zwn_attach
    // applies it to the new service.
    if (R != NULL) {
        R->reset();
    }
}
