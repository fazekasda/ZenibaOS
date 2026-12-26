// SPDX-License-Identifier: Apache-2.0
//
// The native network service of the experimental image (plan row N45). See
// zeniba_net_service.h.
//
// What lives here and what does not. The rules are Rust (firmware/src/net/ffi:
// the station machine, the Settings rules, the time query, the scan service
// and the transfer table). The mechanisms are the C leaves of firmware/net.
// This file only
//  - keeps the radio configuration and runs the action the station rules
//    return,
//  - fills the tables the runtime bindings take (zwn_service_t, znlg_service_t,
//    the time and scan ports) and the stream calls the transfer table needs,
//  - orders one bounded step, and the start, shutdown and quiesce sequences,
//  - owns the module `zeniba_netsvc`.
// It decides nothing about a join, a retry, a link number or a transfer.
//
// Secrets. The SSID and key of the configuration live in one place
// (S.config), are passed to the driver by pointer and are zeroed when the
// configuration is dropped and at shutdown. Nothing here logs, formats or
// returns them. Error text is a fixed string.
//
// Locks. Raw lwIP and the radio driver are used under CYW43_THREAD_ENTER.
// Mbed TLS runs outside it; zn_tls_bio takes it around each transport call.
// The Rust tables take their own spin lock and never call out while
// holding it for more than one C leaf call, always in the order
// transfer table, then CYW43. Nothing that holds the CYW43 lock calls
// into a Rust table, except the time and scan rules which have their own
// cells and never call back out.

#include <string.h>

#include "py/obj.h"
#include "py/runtime.h"
#include "py/mphal.h"
#include "py/objstr.h"

#include "cyw43.h"
#include "pico/multicore.h"
#include "pico/time.h"

#include "lwip/tcp.h"

#include "mbedtls/ctr_drbg.h"
#include "mbedtls/entropy.h"
#include "mbedtls/ssl.h"
#include "mbedtls/x509_crt.h"

#include "../net/net_abi.h"
#include "../net/station.h"
#include "../net/resolver.h"
#include "../net/udp.h"
#include "../net/time_query.h"
#include "../net/scan.h"
#include "../net/scan_service.h"
#include "../net/tcp_connect.h"
#include "../net/tcp_rx.h"
#include "../net/tcp_tx.h"
#include "../net/tcp_close.h"
#include "../net/trust.h"
#include "../net/tls_bio.h"
#include "../net/tls_client.h"
#include "../net/profile_vfs.h"
#include "../net/znet_pools.h"

#include "modznet.h"
#include "zeniba_net_cover.h"
#include "zeniba_net_handover.h"
#include "zeniba_net_legacy.h"
#include "zeniba_loader.h"
#include "zeniba_relay.h"
#include "zeniba_net_life.h"
#include "zeniba_net_service.h"
#include "zeniba_supervisor.h"
#include "zeniba_wifi_native.h"

#ifndef ZNS_COUNTRY
#define ZNS_COUNTRY ((uint32_t)'X' | ((uint32_t)'X' << 8)) // worldwide, revision 0
#endif

#define ZNS_SLOTS 2u
#define ZNS_SYSTEM 0xFFu
#define ZNS_CLOSE_MS 1000u

// The image's lwipopts.h sizes the pool by the rule of znet_pools.h.
_Static_assert(PBUF_POOL_SIZE >= ZNS_RX_PBUFS + 2 * MEMP_NUM_TCP_PCB + 2,
    "the pool holds what the receive table may keep, with room left");

// ---- the Rust side (firmware/src/net/ffi) ----------------------------------

typedef struct {
    uint32_t interface_epoch;
    uint32_t sequence;
    uint8_t mode, phase, cause;
    int8_t failure;
} znx_link_t;

typedef struct {
    uint32_t joins, retries, link_lost, join_ms;
} znx_counters_t;

typedef struct {
    uint64_t detail, received, delivered;
    uint32_t phase, ended, closed;
    int32_t code;
    uint32_t status;
    int32_t length;
    uint32_t available;
} znx_live_t;

typedef struct {
    uint32_t index, sequence, id, slot, generation, op, created;
    int32_t deadline_ms, idle_ms;
    uint32_t check_clock, port, host_len, path_len;
    uint8_t host[256];
    uint8_t path[260];
    znx_live_t live;
} znx_info_t;

typedef struct {
    int32_t kind, count, want, hold, hold_want, eof, fault, code;
    uint32_t detail;
} zns_io_t;

void znx_station_reset(uint32_t now, uint32_t epoch, uint32_t sequence);
void znx_station_resume(uint32_t now, int32_t have, uint32_t epoch, uint32_t sequence);
int32_t znx_station_step(uint32_t now, int32_t kind, int32_t a, int32_t b, int32_t c);
void znx_station_link(znx_link_t *out);
void znx_station_fill(zn_link_snapshot_t *out);
void znx_station_counters(znx_counters_t *out);

void znx_time_reset(void);
void znx_scan_reinit(void);

int32_t znx_xfer_validate(const uint8_t *url, uint32_t url_len, int32_t buffer, int32_t deadline_ms,
    int32_t idle_ms, const uint8_t **msg);
int32_t znx_xfer_open(uint32_t slot, uint32_t generation, uint32_t vm_epoch, const uint8_t *url,
    uint32_t url_len, int32_t buffer, int32_t deadline_ms, int32_t idle_ms, uint32_t check_clock,
    uint32_t op, uint32_t now, znx_info_t *out, const uint8_t **msg);
int32_t znx_xfer_find(uint32_t slot, uint32_t generation, uint32_t id, znx_info_t *out);
int32_t znx_xfer_live(uint32_t index, uint32_t sequence, znx_live_t *out);
int32_t znx_xfer_read(uint32_t index, uint32_t sequence, uint8_t *buf, uint32_t len);
int32_t znx_xfer_close(uint32_t index, uint32_t sequence);
int32_t znx_xfer_header(uint32_t index, uint32_t sequence, const uint8_t *name, uint32_t name_len,
    uint8_t *out, uint32_t cap);
void znx_xfer_owner_stopped(uint32_t slot, uint32_t generation);
void znx_xfer_shutdown(void);
uint32_t znx_xfer_reset(void);
void znx_xfer_poll(int32_t link, uint32_t now);
void znx_xfer_interrupt(uint32_t *ended);
uint32_t znx_xfer_live_count(void);

// The Settings rules and the scan and time rule tables are Rust too.
void znx_wifi_reset(void);
void znx_wifi_attach(const void *service);
void znx_wifi_load(int current, zwn_summary_t *out);
int znx_wifi_valid(int which, const uint8_t *text, size_t len);
int znx_wifi_save(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl, int select,
    zwn_summary_t *out, zwn_err_t *err);
int znx_wifi_select(const uint8_t *ssid, size_t sl, zwn_summary_t *out, zwn_err_t *err);
int znx_wifi_forget(const uint8_t *ssid, size_t sl, zwn_summary_t *out, zwn_err_t *err);
int znx_wifi_replace(const uint8_t *old, size_t ol, const uint8_t *ssid, size_t sl,
    const uint8_t *key, size_t kl, int select, zwn_summary_t *out, zwn_err_t *err);
int znx_wifi_edit(const uint8_t *ssid, size_t sl, const uint8_t *new_ssid, size_t nl,
    const uint8_t *key, size_t kl, zwn_summary_t *out, zwn_err_t *err);
int znx_wifi_start(zwn_err_t *err);
void znx_wifi_reconnect(zwn_outcome_t *out);
uint32_t znx_wifi_request(void);
int znx_wifi_result(uint32_t n, zwn_outcome_t *out);
int znx_wifi_poll(zwn_op_t *op);
int znx_wifi_join_network(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl, int save,
    const uint8_t *replace, size_t rl, int discard, uint32_t timeout_ms, zwn_trial_t *out,
    zwn_err_t *err);
int znx_wifi_cancel_join(zwn_trial_t *out, zwn_err_t *err);
int znx_wifi_trial(zwn_trial_t *out);
int znx_wifi_disable(zwn_disabled_t *out, zwn_err_t *err);
int znx_wifi_forget_network(const uint8_t *ssid, size_t sl, zwn_forgot_t *out, zwn_err_t *err);
int znx_wifi_forget_all(int confirm, zwn_forgot_t *out, zwn_err_t *err);
int znx_wifi_source(void);

uint32_t znx_time_wait_ms(void *ctx, uint32_t now);
int znx_time_query(void *ctx, uint16_t port, uint32_t now, uint32_t *id, uint32_t *wait);
uint32_t znx_time_poll(void *ctx, uint32_t now, int link_down);
void znx_time_lookup_refused(void *ctx, uint32_t id, uint32_t error);
void znx_time_lookup_failed(void *ctx, uint32_t id, uint32_t error, uint32_t now);
bool znx_time_resolved(void *ctx, uint32_t id, uint32_t address, const uint8_t cookie[ZN_TIME_COOKIE],
    uint32_t now, uint8_t *request);
void znx_time_io_failed(void *ctx, uint32_t id, uint32_t error, uint32_t now);
void znx_time_datagram(void *ctx, uint32_t id, uint32_t address, uint16_t port, const uint8_t *data,
    size_t length, uint32_t now);
void znx_time_cancel(void *ctx, uint32_t id);
void znx_time_link_ended(void *ctx, uint8_t link);
void znx_time_shutdown(void *ctx);
bool znx_time_running(void *ctx, uint32_t id);
bool znx_time_result(void *ctx, uint32_t id, uint8_t *code, uint32_t *detail);
bool znx_time_utc(void *ctx, uint32_t id, uint32_t now, uint32_t *seconds);
bool znx_time_rtt_ms(void *ctx, uint32_t id, int32_t *rtt);
bool znx_time_ignored(void *ctx, uint32_t id, uint32_t *count);

int32_t znx_scan_request(void *ctx, int passive, const zn_scan_station_t *st, int table_busy,
    uint32_t *reader);
void znx_scan_started(void *ctx, uint32_t reader, int32_t rc, int32_t err, uint32_t table,
    const zn_scan_station_t *st, zn_scan_effects_t *fx);
void znx_scan_ended(void *ctx, uint32_t table, int32_t outcome, const zn_scan_station_t *st,
    zn_scan_effects_t *fx);
void znx_scan_cancel(void *ctx, uint32_t reader, const zn_scan_station_t *st, zn_scan_effects_t *fx);
void znx_scan_reset(void *ctx, const zn_scan_station_t *st, zn_scan_effects_t *fx);
int32_t znx_scan_state(void *ctx, uint32_t reader, uint32_t *table, int32_t *err);
uint32_t znx_scan_running(void *ctx);

// ---- state ------------------------------------------------------------------

typedef struct {
    zn_identity_t id;
    bool dns, connecting, adopted, tls;
    uint32_t dns_op;
} slot_t;

static struct {
    bool running;
    // A shutdown began and has steps left: stop_next is the first of them.
    bool stopping;
    uint8_t stop_next;
    // The radio configuration. The only copy of the SSID and the key.
    struct {
        bool set;
        uint8_t ssid[ZN_STATION_SSID_MAX];
        uint8_t ssid_len;
        uint8_t key[ZN_STATION_KEY_MAX];
        uint8_t key_len;
    } config;
    zn_station_t st;
    int8_t reading;
    uint8_t last_action; // 1 join, 2 leave: what a refusal was for
    uint32_t epoch;
    uint32_t published_sequence;
    bool published;
    zn_link_snapshot_t last;
    znx_link_t link;
    zn_resolver_t res;
    zn_udp_t udp;
    zn_time_t tm;
    zn_tcp_connect_t tcn;
    zn_tcp_rx_t rx;
    zn_tcp_tx_t tx[ZNS_SLOTS];
    zn_tcp_close_t cl;
    zn_tls_client_t tls[ZNS_SLOTS];
    zn_tls_bio_lock_t bio_lock;
    zt_anchor_t anchor;
    bool anchor_ok;
    mbedtls_entropy_context entropy;
    mbedtls_ctr_drbg_context drbg;
    bool rng_ok;
    slot_t slot[ZNS_SLOTS];
    uint32_t identity_sequence;
    zns_stats_t stats;
} S;

static const zn_scan_rules_t scan_rules;
static bool vm_started;

static void lock(void *ctx) {
    (void)ctx;
    CYW43_THREAD_ENTER
}

static void unlock(void *ctx) {
    (void)ctx;
    CYW43_THREAD_EXIT
}

// ---- the radio --------------------------------------------------------------

// Runs the radio action the station rules asked for. Core 0.
static void run_action(int action) {
    if (action == ZN_STATION_ACTION_NONE) {
        return;
    }
    zn_station_config_t cfg = {
        .ssid = S.config.ssid,
        .ssid_length = S.config.ssid_len,
        .key = S.config.key_len != 0 ? S.config.key : NULL,
        .key_length = S.config.key_len,
        .bssid = NULL,
        .channel = 0,
        .country = ZNS_COUNTRY,
    };
    S.last_action = action == ZN_STATION_ACTION_LEAVE ? 2 : 1;
    CYW43_THREAD_ENTER
    int rc = zn_station_run(&S.st, action, S.config.set ? &cfg : NULL);
    CYW43_THREAD_EXIT
    // A refusal arrives with the next observation (zn_station_observe).
    (void)rc;
}

static int link_number(const znx_link_t *l) {
    switch (l->phase) {
        case ZN_LINK_PHASE_STARTING: return 1;
        case ZN_LINK_PHASE_UP: return 2;
        case ZN_LINK_PHASE_STOPPING: return 2;
        case ZN_LINK_PHASE_LOST: return 3;
        case ZN_LINK_PHASE_FAILED: return 4;
        default: return 0;
    }
}

static void wipe_config(void) {
    memset(&S.config, 0, sizeof(S.config));
}

static void new_interface_epoch(uint32_t epoch) {
    S.epoch = epoch;
    S.stats.epoch_changes++;
    CYW43_THREAD_ENTER
    zn_resolver_epoch(&S.res, epoch);
    zn_udp_interface(&S.udp, epoch);
    zn_tcp_connect_interface(&S.tcn, epoch);
    zn_tcp_rx_interface(&S.rx, epoch);
    zn_tcp_close_interface(&S.cl, epoch);
    CYW43_THREAD_EXIT
}

static void publish(const zn_link_snapshot_t *snap, uint32_t sequence) {
    zn_link_snapshot_t a = *snap, b = S.last;
    a.rssi = b.rssi = 0;
    if (S.published && S.published_sequence == sequence && memcmp(&a, &b, sizeof a) == 0) {
        // A signal change alone is no link event; the status reads it from S.last.
        S.last.rssi = snap->rssi;
        return;
    }
    S.published = true;
    S.published_sequence = sequence;
    S.last = *snap;
    S.stats.publishes++;
    znb_publish(snap, ZN_STATUS_OK);
}

// One observation of the radio, its rules, the action, the epoch and the
// published snapshot.
static void observe(uint32_t now) {
    zn_link_snapshot_t snap;
    memset(&snap, 0, sizeof snap);
    CYW43_THREAD_ENTER
    zn_station_observation_t o = zn_station_observe(&S.st, &snap);
    CYW43_THREAD_EXIT
    S.reading = o.reading;
    int refused = o.refused ? (o.unanswered ? 3 : S.last_action == 2 ? 2 : 1) : 0;
    run_action(znx_station_step(now, 6, o.reading, refused, 0));
    // K08: the radio stopped answering. The link fails, which ends the
    // connections of its epoch, and the chip is powered off. The station rules
    // start it again after their usual pause. Not while the service stops: its
    // leave already ends the link.
    if (S.running && !S.stopping && zn_station_silent(&S.st)) {
        S.stats.radio_resets++;
        zn_station_mute(&S.st);
        (void)znx_station_step(now, 7, 0, 0, 0);
        znx_station_link(&S.link);
        if (S.link.interface_epoch != S.epoch) {
            new_interface_epoch(S.link.interface_epoch);
        }
        zn_station_power_off(&S.st);
        memset(&snap, 0, sizeof snap);
        CYW43_THREAD_ENTER
        S.reading = zn_station_observe(&S.st, &snap).reading;
        CYW43_THREAD_EXIT
    }
    znx_station_link(&S.link);
    if (S.link.interface_epoch != S.epoch) {
        new_interface_epoch(S.link.interface_epoch);
    }
    znx_station_fill(&snap);
    publish(&snap, S.link.sequence);
}

// ---- the stream calls of the transfer table ---------------------------------

int32_t zns_utc_year(void) {
    // The earliest clock check: the year of the clock, read right before the
    // TLS start (transfer.rs). Nothing here writes the clock or the RTC.
    int64_t days = (int64_t)(mp_hal_time_ns() / 1000000000ull / 86400ull);
    days += 719468; // civil_from_days, Howard Hinnant
    int64_t era = (days >= 0 ? days : days - 146096) / 146097;
    int64_t doe = days - era * 146097;
    int64_t yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    int64_t y = yoe + era * 400;
    int64_t doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    int64_t mp = (5 * doy + 2) / 153;
    int64_t m = mp < 10 ? mp + 3 : mp - 9;
    return (int32_t)(m <= 2 ? y + 1 : y);
}

static zn_identity_t make_identity(uint32_t index) {
    zn_identity_t id = {
        .vm_epoch = znl_epoch(),
        .generation = 0,
        .interface_epoch = S.epoch,
        .sequence = ++S.identity_sequence,
        .index = (uint16_t)index,
        .slot = ZNS_SYSTEM,
        .reserved = 0,
    };
    return id;
}

// An immediate answer is kept until the next dns_poll takes it.
static uint32_t immediate[ZNS_SLOTS];
static bool has_immediate[ZNS_SLOTS];

int32_t zns_dns_start(uint32_t slot, const uint8_t *host, uint32_t len) {
    if (slot >= ZNS_SLOTS) {
        return -1;
    }
    slot_t *c = &S.slot[slot];
    c->id = make_identity(slot + 1u);
    c->dns_op = 0x80000000u | ((c->dns_op + 1u) & 0x7fffffffu);
    zn_resolver_answer_t a;
    CYW43_THREAD_ENTER
    zn_status_t st = zn_resolver_start(&S.res, &c->id, c->dns_op, (const char *)host, len, &a);
    CYW43_THREAD_EXIT
    if (st == ZN_STATUS_OK) {
        memcpy(&immediate[slot], a.address, 4);
        has_immediate[slot] = true;
        c->dns = false;
        return 0;
    }
    if (st == ZN_STATUS_WOULD_BLOCK) {
        c->dns = true;
        return 0;
    }
    return st < 0 ? (int32_t)st : -1;
}

int32_t zns_dns_poll(uint32_t slot, uint32_t *addr) {
    slot_t *c = &S.slot[slot];
    if (has_immediate[slot]) {
        has_immediate[slot] = false;
        *addr = immediate[slot];
        return 1;
    }
    if (!c->dns) {
        return -1;
    }
    zn_resolver_answer_t a;
    CYW43_THREAD_ENTER
    zn_status_t st = zn_resolver_take(&S.res, &c->id, c->dns_op, &a);
    CYW43_THREAD_EXIT
    if (st == ZN_STATUS_WOULD_BLOCK) {
        return 0;
    }
    c->dns = false;
    if (st != ZN_STATUS_OK) {
        return st < 0 ? (int32_t)st : -1;
    }
    uint32_t v;
    memcpy(&v, a.address, 4);
    *addr = v;
    return 1;
}

void zns_dns_cancel(uint32_t slot) {
    slot_t *c = &S.slot[slot];
    has_immediate[slot] = false;
    if (c->dns) {
        CYW43_THREAD_ENTER
        zn_resolver_cancel(&S.res, &c->id, c->dns_op);
        CYW43_THREAD_EXIT
        c->dns = false;
    }
}

int32_t zns_connect(uint32_t slot, uint32_t addr, uint16_t port) {
    slot_t *c = &S.slot[slot];
    c->id = make_identity(slot + 1u);
    zn_tcp_tx_init(&S.tx[slot]);
    CYW43_THREAD_ENTER
    zn_status_t st = zn_tcp_connect_start(&S.tcn, &c->id, S.epoch, addr, port, mp_hal_ticks_ms(), 8000);
    CYW43_THREAD_EXIT
    if (st != ZN_STATUS_OK) {
        return st < 0 ? (int32_t)st : -1;
    }
    c->connecting = true;
    return 0;
}

int32_t zns_connect_poll(uint32_t slot) {
    slot_t *c = &S.slot[slot];
    zn_tcp_connect_result_t r;
    CYW43_THREAD_ENTER
    zn_status_t st = zn_tcp_connect_result(&S.tcn, &c->id, &r);
    if (st != ZN_STATUS_OK) {
        CYW43_THREAD_EXIT
        return -1;
    }
    if (r.state == ZN_TCP_CONNECT_CONNECTING) {
        CYW43_THREAD_EXIT
        return 0;
    }
    if (r.state != ZN_TCP_CONNECT_CONNECTED) {
        CYW43_THREAD_EXIT
        return r.status != 0 ? (int32_t)r.status : -1;
    }
    st = zn_tcp_rx_adopt(&S.rx, &S.tcn, &c->id);
    CYW43_THREAD_EXIT
    if (st != ZN_STATUS_OK) {
        return (int32_t)st;
    }
    c->connecting = false;
    c->adopted = true;
    return 1;
}

static void fault_of(const zn_tls_client_t *c, zn_status_t st, zns_io_t *io) {
    io->kind = 4;
    if (c->state == ZN_TLS_CLIENT_FAILED && c->code != ZN_TLS_OK) {
        io->fault = 2;
        io->code = c->code;
        io->detail = (uint32_t)(c->tls_err < 0 ? -c->tls_err : c->tls_err);
    } else if (st == ZN_STATUS_NO_SPACE) {
        io->fault = 1;
    } else {
        io->fault = 0;
        io->detail = (uint32_t)(-st);
    }
}

static void result_of(const zn_tls_client_t *c, zn_status_t st, size_t n, bool reading, zns_io_t *io) {
    if (st == ZN_STATUS_OK) {
        if (reading && n == 0) {
            io->kind = 1;
            io->eof = zn_tls_client_eof(c);
        } else {
            io->kind = 0;
            io->count = (int32_t)n;
        }
    } else if (st == ZN_STATUS_WOULD_BLOCK) {
        io->kind = 2;
        io->want = c->bio.want;
    } else if (st == ZN_STATUS_BUSY) {
        io->kind = 3;
        io->hold = c->bio.hold;
        io->hold_want = c->bio.hold_want;
    } else {
        fault_of(c, st, io);
    }
}

// The volume of /system has no lock of its own, and a worker on core 1 reads it
// for its imports and assets under the loader's files lock. Core 0 reads the
// trust anchor under it, and both cores the saved-network files (profile_vfs.h).
// Without a worker loop no core 1 read can run, and the lock may not exist yet.
// The order is the transfer or Settings lock first, then this one. Core 1 calls
// into neither with it held. Core 0 holds it with the scheduler locked
// (zeniba_files_guard.c), so no callback that a filesystem call runs can take
// them, or this lock again.
bool zpv_port_lock(void) {
    bool locked = zr_worker_ready();
    if (locked) {
        zl_port_files_lock();
    }
    return locked;
}

void zpv_port_unlock(bool locked) {
    if (locked) {
        zl_port_files_unlock();
    }
}

int32_t zns_tls_start(uint32_t slot, const uint8_t *host, uint32_t len, int32_t check, int32_t year,
    zns_io_t *io) {
    slot_t *c = &S.slot[slot];
    char name[ZN_RESOLVER_NAME_MAX + 1u];
    if (len > ZN_RESOLVER_NAME_MAX) {
        len = ZN_RESOLVER_NAME_MAX;
    }
    memcpy(name, host, len);
    name[len] = 0;
    // The anchor is loaded when the first TLS transfer starts and reloaded
    // when the volume generation moved on (zt_current).
    if (!S.anchor_ok || zt_current(&S.anchor) != ZT_OK) {
        bool locked = zpv_port_lock();
        S.anchor_ok = zt_load(&S.anchor) == ZT_OK;
        zpv_port_unlock(locked);
    }
    zn_tls_client_params_t p = {
        .anchor = &S.anchor,
        .host = name,
        .check_clock = check,
        .utc_year = year,
        .f_rng = mbedtls_ctr_drbg_random,
        .p_rng = &S.drbg,
        .rx = &S.rx,
        .tx = &S.tx[slot],
        .id = &c->id,
        .lock = &S.bio_lock,
    };
    zn_status_t st = zn_tls_client_start(&S.tls[slot], &p);
    c->tls = true;
    if (st == ZN_STATUS_OK) {
        return 0;
    }
    fault_of(&S.tls[slot], st, io);
    return -1;
}

void zns_handshake(uint32_t slot, zns_io_t *io) {
    zn_status_t st = zn_tls_client_handshake(&S.tls[slot]);
    result_of(&S.tls[slot], st, 0, false, io);
}

void zns_write(uint32_t slot, const uint8_t *d, uint32_t len, zns_io_t *io) {
    size_t w = 0;
    zn_status_t st = zn_tls_client_write(&S.tls[slot], d, len, &w);
    result_of(&S.tls[slot], st, w, false, io);
}

void zns_read(uint32_t slot, uint8_t *out, uint32_t len, zns_io_t *io) {
    size_t n = 0;
    zn_status_t st = zn_tls_client_read(&S.tls[slot], out, len, &n);
    result_of(&S.tls[slot], st, n, true, io);
}

void zns_close(uint32_t slot) {
    slot_t *c = &S.slot[slot];
    if (c->tls) {
        zn_tls_client_free(&S.tls[slot]);
        c->tls = false;
    }
    CYW43_THREAD_ENTER
    if (c->adopted) {
        zn_tcp_close_stream(&S.cl, &S.rx, &c->id, mp_hal_ticks_ms(), ZNS_CLOSE_MS);
        c->adopted = false;
    } else if (c->connecting) {
        zn_tcp_connect_release(&S.tcn, &c->id);
        c->connecting = false;
    }
    CYW43_THREAD_EXIT
}

int32_t zns_alive(uint32_t vm_epoch, uint32_t slot, uint32_t generation) {
    return vm_epoch == znl_epoch() && zeniba_sv_occupant((uint8_t)slot) == generation;
}

int32_t zns_notify(uint32_t slot, uint32_t generation, uint32_t op, uint32_t kind, uint32_t arg) {
    return znlg_notify((uint8_t)slot, generation, op, (uint16_t)kind, arg);
}

static uint32_t tx_sent(void *ctx, uint16_t index, struct tcp_pcb *pcb, uint16_t len) {
    (void)ctx;
    return index >= 1 && index <= ZNS_SLOTS ? zn_tcp_tx_sent(&S.tx[index - 1u], pcb, len) : 0;
}

static uint32_t tx_poll(void *ctx, uint16_t index, struct tcp_pcb *pcb) {
    (void)ctx;
    return index >= 1 && index <= ZNS_SLOTS ? zn_tcp_tx_poll(&S.tx[index - 1u], pcb) : 0;
}

static void signal_none(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    (void)index;
    (void)generation;
    (void)flags;
}

// ---- the legacy facade table (N41) ------------------------------------------

static void to_live(const znx_live_t *a, znlg_live_t *b) {
    b->phase = (uint8_t)a->phase;
    b->ended = a->ended != 0;
    b->closed = a->closed != 0;
    b->code = (int16_t)a->code;
    b->detail = a->detail;
    b->status = (uint16_t)a->status;
    b->length = a->length;
    b->available = a->available;
    b->received = a->received;
    b->delivered = a->delivered;
}

static void to_info(const znx_info_t *a, znlg_info_t *b) {
    memset(b, 0, sizeof *b);
    b->ref.index = (uint8_t)a->index;
    b->ref.sequence = a->sequence;
    b->id = (uint16_t)a->id;
    b->slot = (uint8_t)a->slot;
    b->generation = a->generation;
    b->op = a->op;
    b->created = a->created;
    b->deadline_ms = a->deadline_ms;
    b->idle_ms = a->idle_ms;
    b->check_clock = a->check_clock != 0;
    b->port = (uint16_t)a->port;
    uint32_t h = a->host_len > ZNLG_HOST_MAX ? ZNLG_HOST_MAX : a->host_len;
    uint32_t p = a->path_len > ZNLG_PATH_MAX ? ZNLG_PATH_MAX : a->path_len;
    b->host_len = (uint16_t)h;
    b->path_len = (uint16_t)p;
    memcpy(b->host, a->host, h);
    memcpy(b->path, a->path, p);
    to_live(&a->live, &b->live);
}

static int lg_validate(void *ctx, const znlg_open_t *a, const char **message) {
    (void)ctx;
    const uint8_t *msg = NULL;
    int rc = znx_xfer_validate((const uint8_t *)a->url, a->url_len, a->buffer, a->deadline_ms, a->idle_ms, &msg);
    if (rc != 0 && message != NULL) {
        *message = (const char *)msg;
    }
    return rc;
}

static int lg_open(void *ctx, const znlg_open_t *a, znlg_open_result_t *out) {
    (void)ctx;
    znx_info_t info;
    const uint8_t *msg = NULL;
    int rc = znx_xfer_open(a->slot, a->generation, znl_epoch(), (const uint8_t *)a->url, a->url_len,
        a->buffer, a->deadline_ms, a->idle_ms, a->check_clock ? 1u : 0u, a->op, mp_hal_ticks_ms(), &info, &msg);
    if (rc != 0) {
        out->message = (const char *)msg;
        return rc;
    }
    to_info(&info, &out->info);
    out->message = NULL;
    return ZNLG_OK;
}

static int lg_find(void *ctx, uint8_t slot, uint32_t generation, uint16_t id, znlg_info_t *out) {
    (void)ctx;
    znx_info_t info;
    int rc = znx_xfer_find(slot, generation, id, &info);
    if (rc == 0) {
        to_info(&info, out);
    }
    return rc;
}

static int lg_live(void *ctx, const znlg_ref_t *ref, znlg_live_t *out) {
    (void)ctx;
    znx_live_t live;
    int rc = znx_xfer_live(ref->index, ref->sequence, &live);
    if (rc == 0) {
        to_live(&live, out);
    }
    return rc;
}

static int32_t lg_read(void *ctx, const znlg_ref_t *ref, uint8_t *buf, uint32_t len) {
    (void)ctx;
    return znx_xfer_read(ref->index, ref->sequence, buf, len);
}

static int lg_close(void *ctx, const znlg_ref_t *ref) {
    (void)ctx;
    return znx_xfer_close(ref->index, ref->sequence);
}

static int32_t lg_header(void *ctx, const znlg_ref_t *ref, const uint8_t *name, uint32_t name_len,
    uint8_t *out, uint32_t cap) {
    (void)ctx;
    return znx_xfer_header(ref->index, ref->sequence, name, name_len, out, cap);
}

static void lg_owner_stopped(void *ctx, uint8_t slot, uint32_t generation) {
    (void)ctx;
    znx_xfer_owner_stopped(slot, generation);
}

static void lg_shutdown(void *ctx) {
    (void)ctx;
    znx_xfer_shutdown();
}

static const znlg_service_t legacy_service = {
    lg_validate, lg_open, lg_find, lg_live, lg_read, lg_close, lg_header, lg_owner_stopped, lg_shutdown,
};

// ---- the Settings service table (N43) ---------------------------------------

// System code (zeniba_wifi_native.h): core 0 with no instance bound. An app
// runs on core 0 too while it is in the foreground.
int zwn_port_system(void) {
    return get_core_num() == 0 && zl_port_current_slot() < 0;
}

static int sv_interrupt(uint32_t *ended, int32_t *err) {
    (void)err;
    znx_xfer_interrupt(ended);
    return 0;
}

static int sv_leave(int32_t *err) {
    (void)err;
    run_action(znx_station_step(mp_hal_ticks_ms(), 1, 0, 0, 0));
    return 0;
}

static int sv_configure(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl, int32_t *err) {
    (void)err;
    wipe_config();
    S.stats.reconfigs++;
    if (ssid == NULL) {
        return 0;
    }
    if (sl == 0 || sl > ZN_STATION_SSID_MAX || kl > ZN_STATION_KEY_MAX) {
        *err = MP_EINVAL;
        return 1;
    }
    memcpy(S.config.ssid, ssid, sl);
    S.config.ssid_len = (uint8_t)sl;
    if (kl != 0) {
        memcpy(S.config.key, key, kl);
    }
    S.config.key_len = (uint8_t)kl;
    S.config.set = true;
    return 0;
}

static int sv_join(uint32_t timeout_ms, int once, int32_t *err) {
    if (!S.config.set) {
        *err = MP_EINVAL;
        return 1;
    }
    int act = znx_station_step(mp_hal_ticks_ms(), 0, (int32_t)timeout_ms, once, S.reading == ZN_STATION_UP);
    run_action(act);
    return 0;
}

static void sv_off(void) {
    run_action(znx_station_step(mp_hal_ticks_ms(), 3, 0, 0, 0));
}

static void sv_fail(int radio) {
    run_action(radio ? znx_station_step(mp_hal_ticks_ms(), 5, 5, 0, 0) : znx_station_step(mp_hal_ticks_ms(), 4, 0, 0, 0));
}

static int sv_link(void) {
    znx_link_t l;
    znx_station_link(&l);
    return link_number(&l);
}

static uint32_t sv_joins(void) {
    znx_counters_t c;
    znx_station_counters(&c);
    return c.joins;
}

static int sv_network(uint8_t *buf, size_t cap) {
    if (!S.config.set) {
        return -1;
    }
    size_t n = S.config.ssid_len < cap ? S.config.ssid_len : cap;
    memcpy(buf, S.config.ssid, n);
    return (int)n;
}

static int sv_failure(void) {
    znx_link_t l;
    znx_station_link(&l);
    return l.failure < 0 ? ZWN_FAIL_NONE : l.failure;
}

static int sv_details(int32_t *rssi, uint32_t *ip4) {
    *rssi = 0;
    *ip4 = 0;
    if (S.published && (S.last.valid & ZN_LINK_HAS_ADDRESS) != 0) {
        *ip4 = ((uint32_t)S.last.address[0] << 24) | ((uint32_t)S.last.address[1] << 16) |
            ((uint32_t)S.last.address[2] << 8) | S.last.address[3];
        if ((S.last.valid & ZN_LINK_HAS_RSSI) != 0) {
            *rssi = S.last.rssi;
        }
        return 1;
    }
    return 0;
}

static uint32_t sv_live_transfers(void) {
    return znx_xfer_live_count();
}

static void sv_set_power_save(int on) {
    CYW43_THREAD_ENTER
    zn_station_set_power_save(&S.st, on != 0);
    CYW43_THREAD_EXIT
}

static uint32_t sv_time_wait_ms(void) {
    return zn_time_wait_ms(&S.tm);
}

static int sv_time_query(const char *host, size_t len, uint16_t port, uint32_t *id, uint32_t *wait) {
    zn_identity_t sys = make_identity(0);
    switch (zn_time_query(&S.tm, &sys, host, len, port, id, wait)) {
        case ZN_STATUS_OK: return 0;
        case ZN_STATUS_INVALID: return 1;
        case ZN_STATUS_BUSY: return 2;
        default: return 3;
    }
}

static int sv_time_result(uint32_t id, uint8_t *code, uint32_t *detail) {
    return zn_time_result(&S.tm, id, code, detail);
}

static int sv_time_utc(uint32_t id, uint32_t *seconds) {
    return zn_time_utc(&S.tm, id, seconds);
}

static int sv_time_rtt(uint32_t id, int32_t *rtt) {
    return zn_time_rtt_ms(&S.tm, id, rtt);
}

static int sv_time_ignored(uint32_t id, uint32_t *count) {
    return zn_time_ignored(&S.tm, id, count);
}

static void sv_time_cancel(uint32_t id) {
    zn_time_cancel(&S.tm, id);
}

static const zwn_service_t settings_service = {
    zwn_port_system, sv_interrupt, sv_leave, sv_configure, sv_join, sv_off, sv_fail, sv_link, sv_joins,
    sv_network, sv_failure, sv_details, sv_live_transfers, sv_set_power_save, sv_time_wait_ms,
    sv_time_query, sv_time_result, sv_time_utc, sv_time_rtt, sv_time_ignored, sv_time_cancel,
};

static const zwn_rules_t settings_rules = {
    znx_wifi_reset, znx_wifi_attach, znx_wifi_load, znx_wifi_valid, znx_wifi_save, znx_wifi_select,
    znx_wifi_forget, znx_wifi_replace, znx_wifi_edit, znx_wifi_start, znx_wifi_reconnect,
    znx_wifi_request, znx_wifi_result, znx_wifi_poll, znx_wifi_join_network, znx_wifi_cancel_join,
    znx_wifi_trial, znx_wifi_disable, znx_wifi_forget_network, znx_wifi_forget_all, znx_wifi_source,
};

// ---- ports of the time and scan leaves --------------------------------------

static uint32_t port_now(void *ctx) {
    (void)ctx;
    return mp_hal_ticks_ms();
}

static bool port_random(void *ctx, uint8_t *out, size_t n) {
    (void)ctx;
    return S.rng_ok && mbedtls_ctr_drbg_random(&S.drbg, out, n) == 0;
}

static void scan_read(void *ctx, zn_scan_station_t *out) {
    (void)ctx;
    memset(out, 0, sizeof *out);
    CYW43_THREAD_ENTER
    out->active = (cyw43_state.itf_state & (1u << CYW43_ITF_STA)) != 0;
    out->ap = (cyw43_state.itf_state & (1u << CYW43_ITF_AP)) != 0;
    // The station's fresh-address status, not the join-only one: UP once the
    // station holds a fresh address, NOIP while it is up without one.
    out->status = zn_station_scan_link_locked(&S.st);
    CYW43_THREAD_EXIT
    out->epoch = S.epoch;
}

static int scan_set_active(void *ctx, int on) {
    (void)ctx;
    CYW43_THREAD_ENTER
    cyw43_wifi_set_up(&cyw43_state, CYW43_ITF_STA, on != 0, ZNS_COUNTRY);
    CYW43_THREAD_EXIT
    // A scan of a dead chip must not keep the bus claimed (K08).
    (void)zn_station_release_bus(&cyw43_state);
    return 0;
}

static void scan_notify(void *ctx, uint32_t reader) {
    (void)ctx;
    (void)reader;
}

static const zn_scan_station_port_t scan_port = {NULL, scan_read, scan_set_active, scan_notify};

static const zn_scan_rules_t scan_rules = {
    NULL, znx_scan_request, znx_scan_started, znx_scan_ended, znx_scan_cancel, znx_scan_reset,
    znx_scan_state, znx_scan_running,
};

static const zn_time_rules_t time_rules = {
    NULL, znx_time_wait_ms, znx_time_query, znx_time_poll, znx_time_lookup_refused,
    znx_time_lookup_failed, znx_time_resolved, znx_time_io_failed, znx_time_datagram, znx_time_cancel,
    znx_time_link_ended, znx_time_shutdown, znx_time_running, znx_time_result, znx_time_utc,
    znx_time_rtt_ms, znx_time_ignored,
};

static void resolver_signal(void *ctx, const zn_identity_t *id, uint32_t op) {
    (void)ctx;
    (void)id;
    (void)op;
}

// ---- start, step, shutdown --------------------------------------------------

static void ensure_radio_driver(void) {
    // MicroPython brings the CYW43 driver and lwIP up on the first
    // network.WLAN(), as V1's Port did. Nothing else here initialises them.
    mp_obj_t net = mp_import_name(MP_QSTR_network, mp_const_none, MP_OBJ_NEW_SMALL_INT(0));
    mp_obj_t wlan = mp_load_attr(net, MP_QSTR_WLAN);
    mp_call_function_1(wlan, MP_OBJ_NEW_SMALL_INT(0));
}

static bool start_service(void) {
    ensure_radio_driver();
    memset(&S, 0, sizeof S);
    S.bio_lock = (zn_tls_bio_lock_t){lock, unlock, NULL};
    mbedtls_entropy_init(&S.entropy);
    mbedtls_ctr_drbg_init(&S.drbg);
    S.rng_ok = mbedtls_ctr_drbg_seed(&S.drbg, mbedtls_entropy_func, &S.entropy, (const unsigned char *)"zns", 3) == 0;
    zn_station_init(&S.st, &cyw43_state);
    znx_link_t l;
    // A restart in this VM continues the last published epoch and sequence:
    // the watchers of the old service never see them repeat.
    zn_link_snapshot_t last_pub = {0};
    bool have_pub = znb_last(&last_pub);
    znx_station_resume(mp_hal_ticks_ms(), have_pub ? 1 : 0, last_pub.interface_epoch,
        last_pub.sequence);
    znx_station_link(&l);
    S.link = l;
    S.epoch = l.interface_epoch;
    zn_resolver_port_t rp = {lock, unlock, resolver_signal, NULL};
    zn_resolver_init(&S.res, &rp, S.epoch);
    zn_udp_init(&S.udp, signal_none, NULL);
    zn_time_port_t tp = {lock, unlock, port_now, port_random, NULL};
    znx_time_reset();
    zn_time_init(&S.tm, &time_rules, &tp, &S.res, &S.udp);
    zn_tcp_connect_init(&S.tcn, signal_none, NULL);
    zn_tcp_rx_init(&S.rx, signal_none, NULL, TCP_WND, ZNS_RX_PBUFS);
    zn_tcp_rx_hooks_t hooks = {tx_sent, tx_poll, NULL};
    zn_tcp_rx_hooks(&S.rx, &hooks);
    zn_tcp_close_init(&S.cl);
    for (unsigned i = 0; i < ZNS_SLOTS; i++) {
        zn_tcp_tx_init(&S.tx[i]);
    }
    znx_scan_reinit();
    zn_scansvc_init(&scan_rules, &scan_port);
    znx_xfer_reset();
    znlg_bind(&legacy_service, NULL);
    znh_service_started();
    zwn_attach(&settings_service);
    S.running = true;
    S.stats.starts++;
    return true;
}

// Order: transfers, time query, scan, link, the handover, the bindings.
// A step that raises ends the shutdown there: the next call starts again with
// that step, so each one runs once to completion, and until the last one has,
// the service polls nothing and cannot be started.
enum {
    STOP_SETTINGS,
    STOP_LEGACY,
    STOP_TRANSFERS,
    STOP_TIME,
    STOP_SCAN,
    STOP_LINK,
    STOP_OBSERVE,
    STOP_SOCKETS,
    STOP_HANDOVER,
    STOP_WIPE,
};

// Every caller holds the watchdog cover (zeniba_net_cover.h); each step is
// recorded, so a hang reboots the badge and names the step it stopped in.
static void stop_service(void) {
    // No new scan from here on, also when an earlier call raised.
    zn_scansvc_close();
    if (!S.running) {
        return;
    }
    S.stopping = true;
    switch (S.stop_next) {
        case STOP_SETTINGS:
            znc_step(ZNC_STEP_SETTINGS);
            zwn_attach(NULL);
            S.stop_next++;
            // fall through
        case STOP_LEGACY:
            znc_step(ZNC_STEP_LEGACY);
            znlg_shutdown();
            S.stop_next++;
            // fall through
        case STOP_TRANSFERS:
            znc_step(ZNC_STEP_TRANSFERS);
            znx_xfer_shutdown();
            S.stop_next++;
            // fall through
        case STOP_TIME:
            znc_step(ZNC_STEP_TIME);
            zn_time_shutdown(&S.tm);
            S.stop_next++;
            // fall through
        case STOP_SCAN:
            znc_step(ZNC_STEP_SCAN);
            zn_scansvc_reset(mp_hal_ticks_ms());
            S.stop_next++;
            // fall through
        case STOP_LINK:
            znc_step(ZNC_STEP_LEAVE);
            run_action(znx_station_step(mp_hal_ticks_ms(), 2, 0, 0, 0));
            S.stop_next++;
            // fall through
        case STOP_OBSERVE:
            znc_step(ZNC_STEP_OBSERVE);
            // The link is offline now: publish it, so a restart continues from it.
            observe(mp_hal_ticks_ms());
            S.stop_next++;
            // fall through
        case STOP_SOCKETS:
            znc_step(ZNC_STEP_SOCKETS);
            CYW43_THREAD_ENTER
            zn_tcp_close_reset(&S.cl, znl_epoch() + 1u);
            // No poll comes any more to end a closed connection at its deadline.
            zn_tcp_close_cut(&S.cl);
            zn_tcp_rx_reset(&S.rx, znl_epoch() + 1u);
            zn_tcp_connect_reset(&S.tcn, znl_epoch() + 1u);
            zn_udp_reset(&S.udp, znl_epoch() + 1u);
            zn_resolver_reset(&S.res);
            CYW43_THREAD_EXIT
            S.stop_next++;
            // fall through
        case STOP_HANDOVER:
            znc_step(ZNC_STEP_HANDOVER);
            znh_service_stopped();
            znlg_bind(NULL, NULL);
            S.stop_next++;
            // fall through
        case STOP_WIPE:
            znc_step(ZNC_STEP_WIPE);
            wipe_config();
            mbedtls_ctr_drbg_free(&S.drbg);
            mbedtls_entropy_free(&S.entropy);
            zt_clear(&S.anchor);
            S.anchor_ok = false;
            S.stop_next++;
    }
    S.running = false;
    S.stats.shutdowns++;
}

static void step(void) {
    if (!S.running || S.stopping) {
        return;
    }
    uint32_t now = mp_hal_ticks_ms();
    S.stats.steps++;
    observe(now);
    int link = link_number(&S.link);
    zn_time_step(&S.tm, (uint8_t)link, link == 2);
    zn_scansvc_step(now);
    CYW43_THREAD_ENTER
    zn_tcp_connect_poll(&S.tcn, now);
    zn_tcp_close_poll(&S.cl, now);
    CYW43_THREAD_EXIT
    znx_xfer_poll(link, now);
    znh_step();
}

bool zns_running(void) {
    return S.running;
}

zns_stats_t zns_stats(void) {
    return S.stats;
}

// ---- Settings serialization (zeniba_wifi_native.h) ---------------------------

static mp_thread_mutex_t zwn_mutex;
static volatile uint8_t zwn_owner; // 0 free, else core number + 1
static uint32_t zwn_depth;

void zwn_port_lock(void) {
    uint8_t me = (uint8_t)(get_core_num() + 1u);
    if (zwn_owner == me) {
        zwn_depth++;
        return;
    }
    mp_thread_mutex_lock(&zwn_mutex, 1);
    zwn_owner = me;
    zwn_depth = 1;
}

void zwn_port_unlock(void) {
    if (--zwn_depth == 0) {
        zwn_owner = 0;
        mp_thread_mutex_unlock(&zwn_mutex);
    }
}

// Reported once per hardware boot: the serial line at the first VM start,
// zeniba_netsvc.shutdown_hang() for as long as the boot lasts.
static bool hang_logged;

void zns_vm_start(void) {
    znc_boot();
    uint8_t caller, step;
    bool earlier;
    if (!hang_logged && znc_report(&caller, &step, &earlier)) {
        hang_logged = true;
        mp_printf(&mp_plat_print, "ZenibaOS: network shutdown (%s) hung at step %s%s; the watchdog rebooted\n",
            znc_caller_name(caller), znc_step_name(step), earlier ? " (another watchdog's deadline)" : "");
    }
    vm_started = true;
    mp_thread_mutex_init(&zwn_mutex);
    zwn_owner = 0;
    zwn_depth = 0;
    znlg_reset();
    znh_reset();
    zwn_init(&settings_rules);
}

// Inside a soft reset the runtime's cover is already armed and this one only
// nests in it. An exception ends this level of the cover and is raised
// again. The soft reset's own level stays armed then, and reboots the badge
// instead of leaving it in nlr_jump_fail() (runtime-shutdown-cover.patch).
void zns_vm_end(void) {
    znc_arm(ZNC_CALLER_VM_END);
    nlr_buf_t nlr;
    if (nlr_push(&nlr) != 0) {
        znc_disarm();
        nlr_jump(nlr.ret_val);
    }
    #ifdef ZNC_TEST_STUCK_SHUTDOWN
    znc_test_stuck_shutdown();
    #endif
    stop_service();
    znc_step(ZNC_STEP_SETTINGS_RESET);
    zwn_reset();
    znc_step(ZNC_STEP_VOLUME);
    zpv_detach();
    vm_started = false;
    nlr_pop();
    znc_disarm();
}

// ---- the module zeniba_netsvc ------------------------------------------------

typedef struct {
    mp_obj_base_t base;
} service_obj_t;

// One object serves every caller, and every app can import this module. Only
// system code may change the service or get that object (zwn_port_system).
// This isolates apps from each other's mistakes and is not a security
// boundary (docs/instance-loader.md): a callback an app registers with the
// scheduler, a timer or an interrupt runs with no instance bound.
static void require_system(void) {
    if (!zwn_port_system()) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("system code only"));
    }
}

static mp_obj_t sv_poll(mp_obj_t self) {
    (void)self;
    require_system();
    step();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(sv_poll_obj, sv_poll);

// The shell's stop_guests() calls this for Sleep and USB disk mode, with the
// guests stopped. An exception ends this level of the cover and is raised
// again to the caller, so the cover ends on that path too.
static mp_obj_t sv_shutdown(mp_obj_t self) {
    (void)self;
    require_system();
    // A worker on core 1 may be inside a call into the service. It leaves its
    // slot only when core 0 has taken its answer to the Stop, which core 1 sends
    // after its last callback, and only core 0 fills the slot again. After a
    // soft reset the slot keeps its old occupant until the next init(). The
    // worker loop is gone then, and without it no callback runs on core 1.
    if (zeniba_sv_occupant(ZENIBA_SLOT_WORKER) != 0 && zr_worker_ready()) {
        mp_raise_OSError(MP_EBUSY);
    }
    znc_arm(ZNC_CALLER_SHUTDOWN);
    nlr_buf_t nlr;
    if (nlr_push(&nlr) != 0) {
        znc_disarm();
        nlr_jump(nlr.ret_val);
    }
    #ifdef ZNC_TEST_STUCK_SHUTDOWN
    znc_test_stuck_shutdown();
    #endif
    stop_service();
    nlr_pop();
    znc_disarm();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(sv_shutdown_obj, sv_shutdown);

static mp_obj_t sv_instance_stopped(mp_obj_t self, mp_obj_t slot, mp_obj_t generation) {
    (void)self;
    require_system();
    znlg_owner_stopped((uint8_t)mp_obj_get_int(slot), (uint32_t)mp_obj_get_int(generation));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_3(sv_instance_stopped_obj, sv_instance_stopped);

static mp_obj_t wifi_attr(qstr name) {
    return mp_load_attr(mp_load_attr(mp_import_name(MP_QSTR_zeniba_wifi, mp_const_none, MP_OBJ_NEW_SMALL_INT(0)),
        MP_QSTR_svc), name);
}

static mp_obj_t sv_time_wait_ms_py(mp_obj_t self) {
    (void)self;
    require_system();
    return mp_call_function_0(wifi_attr(MP_QSTR_time_wait_ms));
}
static MP_DEFINE_CONST_FUN_OBJ_1(sv_time_wait_ms_py_obj, sv_time_wait_ms_py);

static mp_obj_t sv_query_time_py(size_t n_args, const mp_obj_t *args) {
    require_system();
    return mp_call_function_n_kw(wifi_attr(MP_QSTR_query_time), n_args - 1u, 0, args + 1);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sv_query_time_py_obj, 2, 3, sv_query_time_py);

static void sv_attr(mp_obj_t self, qstr attr, mp_obj_t *dest) {
    (void)self;
    if (dest[0] != MP_OBJ_NULL) {
        return; // no stores
    }
    if (attr == MP_QSTR_link) {
        dest[0] = MP_OBJ_NEW_SMALL_INT(S.running ? sv_link() : 0);
    } else if (attr == MP_QSTR_power_save) {
        dest[0] = mp_call_function_0(mp_load_attr(
            mp_import_name(MP_QSTR_zeniba_wifi, mp_const_none, MP_OBJ_NEW_SMALL_INT(0)), MP_QSTR_power_save));
    } else {
        dest[1] = MP_OBJ_SENTINEL;
    }
}

static const mp_rom_map_elem_t sv_locals_table[] = {
    {MP_ROM_QSTR(MP_QSTR_poll), MP_ROM_PTR(&sv_poll_obj)},
    {MP_ROM_QSTR(MP_QSTR_shutdown), MP_ROM_PTR(&sv_shutdown_obj)},
    {MP_ROM_QSTR(MP_QSTR_instance_stopped), MP_ROM_PTR(&sv_instance_stopped_obj)},
    {MP_ROM_QSTR(MP_QSTR_time_wait_ms), MP_ROM_PTR(&sv_time_wait_ms_py_obj)},
    {MP_ROM_QSTR(MP_QSTR_query_time), MP_ROM_PTR(&sv_query_time_py_obj)},
};
static MP_DEFINE_CONST_DICT(sv_locals, sv_locals_table);
MP_DEFINE_CONST_OBJ_TYPE(zns_service_type, MP_QSTR_Service, MP_TYPE_FLAG_NONE, attr, sv_attr, locals_dict, &sv_locals);
static const service_obj_t service_obj = {{&zns_service_type}};

static mp_obj_t zns_start(mp_obj_t z) {
    (void)z;
    require_system();
    if (!vm_started) {
        mp_raise_OSError(MP_ENODEV);
    }
    if (S.stopping && S.running) {
        // shutdown() has to finish first.
        mp_raise_OSError(MP_EBUSY);
    }
    if (S.running) {
        return MP_OBJ_FROM_PTR(&service_obj);
    }
    if (!start_service()) {
        mp_raise_OSError(MP_EIO);
    }
    // Last: a worker on core 1 may already be asking for a scan.
    zn_scansvc_open();
    return MP_OBJ_FROM_PTR(&service_obj);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zns_start_obj, zns_start);

// None, or (caller, step, earlier) when a network shutdown hung and the
// watchdog cover rebooted the badge before this boot.
static mp_obj_t zns_shutdown_hang(void) {
    uint8_t caller, step;
    bool earlier;
    if (!znc_report(&caller, &step, &earlier)) {
        return mp_const_none;
    }
    const char *c = znc_caller_name(caller), *s = znc_step_name(step);
    mp_obj_t items[3] = {
        mp_obj_new_str(c, strlen(c)),
        mp_obj_new_str(s, strlen(s)),
        mp_obj_new_bool(earlier),
    };
    return mp_obj_new_tuple(3, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zns_shutdown_hang_obj, zns_shutdown_hang);

static mp_obj_t zns_attach_volume(mp_obj_t fs) {
    require_system();
    zpv_attach(fs);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zns_attach_volume_obj, zns_attach_volume);

static mp_obj_t zns_detach_volume(void) {
    require_system();
    zpv_detach();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zns_detach_volume_obj, zns_detach_volume);

static const mp_rom_obj_tuple_t link_names = {
    {&mp_type_tuple}, 5,
    {MP_ROM_QSTR(MP_QSTR_off), MP_ROM_QSTR(MP_QSTR_joining), MP_ROM_QSTR(MP_QSTR_up),
     MP_ROM_QSTR(MP_QSTR_lost), MP_ROM_QSTR(MP_QSTR_failed)},
};

static const mp_rom_map_elem_t module_globals_table[] = {
    {MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR_zeniba_netsvc)},
    {MP_ROM_QSTR(MP_QSTR_start), MP_ROM_PTR(&zns_start_obj)},
    {MP_ROM_QSTR(MP_QSTR_attach_volume), MP_ROM_PTR(&zns_attach_volume_obj)},
    {MP_ROM_QSTR(MP_QSTR_detach_volume), MP_ROM_PTR(&zns_detach_volume_obj)},
    {MP_ROM_QSTR(MP_QSTR_shutdown_hang), MP_ROM_PTR(&zns_shutdown_hang_obj)},
    {MP_ROM_QSTR(MP_QSTR_LINK_NAMES), MP_ROM_PTR(&link_names)},
};
static MP_DEFINE_CONST_DICT(module_globals, module_globals_table);

const mp_obj_module_t zeniba_netsvc_module = {
    .base = {&mp_type_module},
    .globals = (mp_obj_dict_t *)&module_globals,
};
MP_REGISTER_MODULE(MP_QSTR_zeniba_netsvc, zeniba_netsvc_module);
