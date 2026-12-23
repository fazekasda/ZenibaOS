// SPDX-License-Identifier: Apache-2.0
//
// The native Settings and time surface (plan row N43): the module
// `zeniba_wifi`, the scan helper `zeniba_wifiscan` and the time half of the
// network service, as the Settings pages, the shell and the apps see them in
// V1. zeniba_wifi_native.c is the binding. It decides nothing: every rule is
// reached through one of three tables.
//
//   zwn_rules_t    the decisions of firmware/src/net: the profile codec,
//                  store and edits (N16 to N20), the trial joins and the
//                  reconnect queue (N24, with the interrupt of N42 as a
//                  Service call). They are Rust. The production export of
//                  this table belongs to the row that links Rust into the
//                  native image (N45); the host tests build it from the
//                  same sources through a test-only shim.
//   zwn_service_t  what the rules and the status need of the network
//                  service: the station, the transfer table, power saving,
//                  the clock and the system time query of N29. N45 fills it
//                  from station.c, the N42 interrupt and time_query.c.
//   scan_service.h the scan binding of N26, called directly: the module is
//                  its only reader on the system side.
//
// The profile files are reached by the rules through profile_vfs.h (N18).
//
// Shapes. Everything V1 returns is a str, int, bool, bytes, list, tuple,
// dict or None, and so is everything here. No SSID or key leaves the module
// in a log or an exception text. Keys never leave the rules at all, except
// into the service's configure call.
//
// Callers. The calls that change the saved networks (save, select, forget,
// replace, edit, rekey), facade(), the calls that change or steer the network
// (start, poll, reconnect, join_network, cancel_join, disable, forget_network,
// forget_all, set_power_save), Service.time_wait_ms, Service.query_time and
// cancel of a time query on the running service are for system code: core 0
// with no app instance bound (zwn_port_system). A query's result and utc have
// no caller check, and cancel returns None for a detached or stale query. The
// reads and the scanner are open to guests. A facade (saved, reload, save,
// select, forget, reconnect, result, link) works for whoever system code hands
// it to, as in V1.
#ifndef ZENIBA_WIFI_NATIVE_H
#define ZENIBA_WIFI_NATIVE_H

#include <stddef.h>
#include <stdint.h>

#define ZWN_NETS 4u
#define ZWN_SSID_MAX 32u
#define ZWN_TEXT 192u

// Summary states, in the order of profile.rs State.
#define ZWN_OK 0
#define ZWN_ABSENT 1
#define ZWN_MALFORMED 2
#define ZWN_UNREADABLE 3
#define ZWN_UNAVAILABLE 4

// Summary sources.
#define ZWN_SRC_NONE 0
#define ZWN_SRC_JSON 1 // wifi.json
#define ZWN_SRC_NEW 2  // wifi.new

typedef struct {
    uint8_t state;
    uint8_t source;
    uint8_t selected; // index into nets, or 0xFF
    uint8_t count;
    uint16_t reason_len;
    char reason[ZWN_TEXT];
    struct {
        uint8_t len;
        uint8_t secured;
        uint8_t ssid[ZWN_SSID_MAX];
    } nets[ZWN_NETS];
} zwn_summary_t;

// Error kinds, the V1 exception classes.
#define ZWN_E_VALUE 1     // ValueError
#define ZWN_E_MALFORMED 2 // MalformedError
#define ZWN_E_FULL 3      // FullError
#define ZWN_E_OS 4        // OSError, errno in err
#define ZWN_E_MEMORY 5    // MemoryError
#define ZWN_E_WIFI 6      // WifiError, state REFUSED

typedef struct {
    uint8_t kind;
    int32_t err; // errno of ZWN_E_OS, else 0
    uint16_t len;
    char text[ZWN_TEXT];
} zwn_err_t;

// Reconnect states.
#define ZWN_JOINING 0
#define ZWN_OFF 1
#define ZWN_REFUSED 2
#define ZWN_FAILED 3
#define ZWN_EXPIRED 4

typedef struct {
    uint8_t state;
    uint32_t interrupted;
    uint16_t reason_len;
    char reason[ZWN_TEXT];
} zwn_outcome_t;

typedef struct {
    uint32_t first, last;
    zwn_outcome_t outcome;
} zwn_op_t;

// Trial modes and phases.
#define ZWN_MODE_ONCE 1
#define ZWN_MODE_SAVED 2
#define ZWN_T_JOINING 0
#define ZWN_T_CONNECTED 1
#define ZWN_T_SAVED 2
#define ZWN_T_NOT_SAVED 3
#define ZWN_T_FAILED 4
#define ZWN_T_CANCELLED 5

// Failures, V1 FAIL_*.
#define ZWN_FAIL_TIMEOUT 0
#define ZWN_FAIL_NOT_FOUND 1
#define ZWN_FAIL_REJECTED 2
#define ZWN_FAIL_NO_ADDRESS 3
#define ZWN_FAIL_JOIN 4
#define ZWN_FAIL_RADIO 5
#define ZWN_FAIL_NONE 0xFF

typedef struct {
    uint32_t n;
    uint32_t interrupted;
    uint8_t mode;
    uint8_t phase;
    uint8_t failure;
    uint8_t ssid_len;
    uint8_t ssid[ZWN_SSID_MAX];
    uint16_t reason_len;
    char reason[ZWN_TEXT];
} zwn_trial_t;

typedef struct {
    uint32_t interrupted;
    uint8_t saved;
    uint16_t reason_len;
    char reason[ZWN_TEXT];
} zwn_disabled_t;

typedef struct {
    zwn_summary_t summary;
    uint8_t disconnected;
    uint32_t interrupted;
} zwn_forgot_t;

// Where the service's network came from, V1 SAVED, ONCE and TRIAL.
#define ZWN_SOURCE_NONE 0
#define ZWN_SOURCE_SAVED 1
#define ZWN_SOURCE_ONCE 2
#define ZWN_SOURCE_TRIAL 3

// The rules of firmware/src/net. Calls return 0, or a ZWN_E_* kind with err
// filled; the ones that cannot fail return their result. A NULL ssid, key or
// replace means V1 None. Every call runs with the module's serialization.
typedef struct {
    void (*reset)(void);
    // The service the rules drive from now on, or NULL: V1 attach(). A new
    // service ends a joining trial and forgets where its network came from.
    void (*attach)(const void *service);
    // V1 load() and current(): never fails.
    void (*load)(int current, zwn_summary_t *out);
    // V1 valid_ssid() (which 0) and valid_key() (which 1).
    int (*valid)(int which, const uint8_t *text, size_t len);
    int (*save)(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl, int select,
        zwn_summary_t *out, zwn_err_t *err);
    int (*select)(const uint8_t *ssid, size_t sl, zwn_summary_t *out, zwn_err_t *err);
    int (*forget)(const uint8_t *ssid, size_t sl, zwn_summary_t *out, zwn_err_t *err);
    int (*replace)(const uint8_t *old, size_t ol, const uint8_t *ssid, size_t sl,
        const uint8_t *key, size_t kl, int select, zwn_summary_t *out, zwn_err_t *err);
    int (*edit)(const uint8_t *ssid, size_t sl, const uint8_t *new_ssid, size_t nl,
        const uint8_t *key, size_t kl, zwn_summary_t *out, zwn_err_t *err);
    // 1 started, 0 none selected, else a kind (WifiError).
    int (*start)(zwn_err_t *err);
    // V1 reconnect() from system code: always an outcome; the binding
    // raises WifiError for REFUSED and FAILED.
    void (*reconnect)(zwn_outcome_t *out);
    uint32_t (*request)(void);
    // 1 done, 0 pending, -1 a number never handed out.
    int (*result)(uint32_t n, zwn_outcome_t *out);
    // 1 and the operation, 0 when nothing was queued.
    int (*poll)(zwn_op_t *op);
    int (*join_network)(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl, int save,
        const uint8_t *replace, size_t rl, int discard, uint32_t timeout_ms, zwn_trial_t *out,
        zwn_err_t *err);
    // 1 and the trial, 0 before the first.
    int (*cancel_join)(zwn_trial_t *out, zwn_err_t *err);
    int (*trial)(zwn_trial_t *out);
    int (*disable)(zwn_disabled_t *out, zwn_err_t *err);
    int (*forget_network)(const uint8_t *ssid, size_t sl, zwn_forgot_t *out, zwn_err_t *err);
    int (*forget_all)(int confirm, zwn_forgot_t *out, zwn_err_t *err);
    int (*source)(void);
} zwn_rules_t;

// Service calls report 0, or 1 for an OSError with its errno in *err, 2 for
// any other exception, 3 for MemoryError. The classes decide the text a
// reason prints; messages never leave the service.
typedef struct {
    // The caller is system code.
    int (*system)(void);
    // Ends every live transfer once (N42). Adds each ERR_LINK end to *ended
    // as it happens.
    int (*interrupt)(uint32_t *ended, int32_t *err);
    int (*leave)(int32_t *err);
    // ssid NULL drops the configuration.
    int (*configure)(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl, int32_t *err);
    int (*join)(uint32_t timeout_ms, int once, int32_t *err);
    void (*off)(void);
    void (*fail)(int radio);
    // 0 off, 1 joining, 2 up, 3 lost, 4 failed.
    int (*link)(void);
    uint32_t (*joins)(void);
    // The configured SSID: its length, or -1 for none.
    int (*network)(uint8_t *buf, size_t cap);
    // ZWN_FAIL_* or ZWN_FAIL_NONE.
    int (*failure)(void);
    // RSSI and IPv4 address (host order) while up. 0 when unknown.
    int (*details)(int32_t *rssi, uint32_t *ip4);
    uint32_t (*live_transfers)(void);
    void (*set_power_save)(int on);
    // The system time query of N29.
    uint32_t (*time_wait_ms)(void);
    // 0 and *id; 1 invalid host or port; 2 a query runs; 3 too soon, with
    // *wait the milliseconds left.
    int (*time_query)(const char *host, size_t len, uint16_t port, uint32_t *id, uint32_t *wait);
    // 1 once ended, with V1's code and detail.
    int (*time_result)(uint32_t id, uint8_t *code, uint32_t *detail);
    int (*time_utc)(uint32_t id, uint32_t *seconds);
    int (*time_rtt)(uint32_t id, int32_t *rtt);
    int (*time_ignored)(uint32_t id, uint32_t *count);
    void (*time_cancel)(uint32_t id);
} zwn_service_t;

// Installs the rules and resets the module. Boot, once, before any import.
// Serialization. Every call into the rules runs between these two. The
// runtime supplies them (zeniba_net_service.c): a recursive lock that spans
// both cores. A host test supplies its own. Calls are balanced; the lock may
// be taken again by the holder.
void zwn_port_lock(void);
void zwn_port_unlock(void);

// 1 when the caller is system code: core 0 with no app instance bound. An app
// runs on core 0 too while it is in the foreground, and every app can import
// the module. The module asks before each call that changes or steers the
// network, with or without a service; zwn_service_t.system() answers the same
// for the rules. Supplied by the runtime (zeniba_net_service.c) or the test.
int zwn_port_system(void);

void zwn_init(const zwn_rules_t *rules);
// Binds the network service, or NULL when it is gone (Sleep, USB disk
// mode): V1 zeniba_wifi.attach(). Applies a stored power saving choice.
void zwn_attach(const zwn_service_t *service);
// New VM, Sleep, USB disk mode: cancel the readers of the scan service, end
// the time query, forget the trial and the reconnect queue and drop the
// service. The service must already be quiescent.
void zwn_reset(void);

#endif // ZENIBA_WIFI_NATIVE_H
