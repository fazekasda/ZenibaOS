// SPDX-License-Identifier: Apache-2.0
//
// The optional captive-style portal binding of `znet` (N78). znet_portal.h
// describes the guest API, the service table and the lock order.
//
// Portal state shares the short port lock of zeniba_net_ops with the HTTP
// server. Service callbacks never run with that lock held: an enable
// transaction reserves the port, releases the lock for the DNS and DHCP
// calls, and records progress; a teardown marks the state inactive under the
// lock and runs the release calls in znpt_step() after unlocking.

#include <stddef.h>
#include <string.h>

#include "py/mperrno.h"
#include "py/obj.h"
#include "py/objstr.h"
#include "py/runtime.h"

#include "modznet.h"
#include "zeniba_ipc_py.h"
#include "zeniba_net_ops.h"
#include "znet_portal.h"

// Rust FFI, firmware/src/net/ffi/portal.rs.
int32_t znx_portal_check_enable(uint32_t port, uint32_t open, uint32_t owned, uint32_t ap_active,
                                const uint8_t *path, uint32_t path_len);
int32_t znx_portal_configure(const uint8_t *path, uint32_t path_len);
void znx_portal_disable(void);
uint32_t znx_portal_active(void);
int32_t znx_portal_classify(const uint8_t *method, uint32_t method_len, const uint8_t *path,
                            uint32_t path_len, const uint8_t *host, uint32_t host_len,
                            uint8_t *out, uint32_t cap);
znp_steps_t znx_portal_rollback(znp_steps_t done, znp_steps_t failed_step);
uint32_t znx_portal_should_teardown(uint32_t trigger, uint32_t mode, uint32_t phase,
                                    uint32_t current_epoch, uint32_t portal_epoch);
void znx_portal_reset(void);

#define ZNP_LOCATION_MAX 300u

typedef struct {
    bool active;
    bool enabling;
    bool tearing;
    bool pending;
    uint8_t server_slot;
    uint32_t server_generation;
    uint16_t port;
    uint8_t owner_slot;
    uint32_t owner_generation;
    uint32_t portal_epoch;
    znp_steps_t applied;
    znp_ap_t ap;
    zn_identity_t identity;
} portal_t;

static const znp_service_t *service;
static void *service_ctx;
static portal_t P;
static uint32_t next_identity_sequence;
static znp_stats_t stats;
#ifdef ZNHT_TEST
static znp_error_t test_configure_failure;
void znpt_test_fail_configure(znp_error_t code) {
    uint32_t s = zno_port_lock();
    test_configure_failure = code;
    zno_port_unlock(s);
}
#endif

// Teardown payload handed from the port-lock section to znpt_step().
typedef struct {
    znp_steps_t applied;
    uint32_t address;
} teardown_t;

static uint32_t new_sequence(void) {
    next_identity_sequence = next_identity_sequence + 1u;
    if (next_identity_sequence == 0) {
        next_identity_sequence = 1;
    }
    return next_identity_sequence;
}

static void release_steps(znp_steps_t steps) {
    if (service == NULL) {
        return;
    }
    if (znp_steps_has(steps, ZNP_STEP_DHCP)) {
        if (service->dhcp_dns != NULL &&
            service->dhcp_dns(service_ctx, false, 0) != 0) {
            stats.errors++;
        }
    }
    if (znp_steps_has(steps, ZNP_STEP_DNS)) {
        if (service->dns_close != NULL && service->dns_close(service_ctx) != 0) {
            stats.errors++;
        }
    }
    if (znp_steps_has(steps, ZNP_STEP_PORT80)) {
        if (service->port_release != NULL) {
            service->port_release(service_ctx, 80);
        }
    }
}

// Marks an active portal for teardown. Called with the port lock held.
static bool pending_teardown_locked(uint32_t trigger) {
    if (!P.active) {
        return false;
    }
    P.active = false;
    P.pending = true;
    P.tearing = true;
    P.applied.bits &= (ZNP_STEP_PORT80.bits | ZNP_STEP_DNS.bits | ZNP_STEP_DHCP.bits |
                       ZNP_STEP_PROBES.bits);
    switch (trigger) {
        case ZNP_TRIGGER_SERVER_CLOSE:
            stats.server_closes++;
            break;
        case ZNP_TRIGGER_OWNER_STOP:
            stats.owner_stops++;
            break;
        case ZNP_TRIGGER_LINK_CHANGE:
            stats.link_teardowns++;
            break;
        case ZNP_TRIGGER_RESET:
            stats.resets++;
            break;
        default:
            break;
    }
    znx_portal_disable();
    return true;
}

void znpt_bind(const znp_service_t *svc, void *ctx) {
    uint32_t s = zno_port_lock();
    service = svc;
    service_ctx = ctx;
    zno_port_unlock(s);
}

static void raise_portal(int32_t code) {
    switch (code) {
        case ZNP_E_INVAL:
            mp_raise_OSError(MP_EINVAL);
        case ZNP_E_CLOSED:
        case ZNP_E_OWNER:
            mp_raise_OSError(MP_EBADF);
        case ZNP_E_NO_SERVICE:
            mp_raise_OSError(MP_ENODEV);
        case ZNP_E_NO_AP:
            mp_raise_OSError(MP_EPERM);
        case ZNP_E_CONFLICT:
            mp_raise_OSError(MP_EADDRINUSE);
        case ZNP_E_STATE:
            mp_raise_OSError(MP_EBUSY);
        default:
            mp_raise_OSError(MP_EIO);
    }
}

static int32_t map_dns_status(int rc) {
    if (rc == ZN_STATUS_OK) {
        return 0;
    }
    if (rc == ZN_STATUS_BUSY || rc == ZN_STATUS_WOULD_BLOCK) {
        return ZNP_E_CONFLICT;
    }
    if (rc == ZN_STATUS_INVALID) {
        return ZNP_E_INVAL;
    }
    return ZNP_E_IO;
}

static const uint8_t *text_arg(mp_obj_t o, size_t *len) {
    if (!mp_obj_is_str_or_bytes(o)) {
        mp_raise_TypeError(MP_ERROR_TEXT("str or bytes expected"));
    }
    GET_STR_DATA_LEN(o, data, n);
    *len = n;
    return data;
}

// Server.portal(path="/") enables; Server.portal(None) disables.
static mp_obj_t znpt_server_portal(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum { ARG_path };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_path, MP_ARG_OBJ, { .u_obj = MP_OBJ_NULL } },
    };
    mp_arg_val_t a[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args - 1, pos_args + 1, kw_args, MP_ARRAY_SIZE(allowed), allowed, a);
    mp_obj_t self = pos_args[0];

    znht_server_info_t info;
    if (!znht_server_info(self, &info) || !znht_server_caller_owns(self) || !info.open) {
        raise_portal(ZNP_E_CLOSED);
    }
    if (!zi_port_core0()) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("core 0 only"));
    }

    bool disable = a[ARG_path].u_obj != MP_OBJ_NULL && a[ARG_path].u_obj == mp_const_none;
    if (disable) {
        uint32_t s = zno_port_lock();
        if (P.active && P.server_slot == info.server_slot &&
            P.server_generation == info.server_generation) {
            pending_teardown_locked(ZNP_TRIGGER_DISABLE);
        }
        zno_port_unlock(s);
        znpt_step();
        return mp_const_none;
    }

    const uint8_t *path = (const uint8_t *)"/";
    size_t path_len = 1;
    if (a[ARG_path].u_obj != MP_OBJ_NULL) {
        path = text_arg(a[ARG_path].u_obj, &path_len);
    }
    if (path_len > 255u) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid portal path"));
    }
    mp_int_t port = info.port;

    const znp_service_t *svc;
    void *svc_ctx;
    uint32_t s = zno_port_lock();
    svc = service;
    svc_ctx = service_ctx;
    if (P.active || P.enabling || P.tearing) {
        zno_port_unlock(s);
        raise_portal(ZNP_E_STATE);
    }
    zno_port_unlock(s);
    if (svc == NULL || svc->ap_query == NULL || svc->port_acquire == NULL ||
        svc->port_release == NULL || svc->dns_open == NULL || svc->dns_close == NULL ||
        svc->dhcp_dns == NULL) {
        raise_portal(ZNP_E_NO_SERVICE);
    }

    // Validate the path before asking the service for the AP state.
    int32_t pre = znx_portal_check_enable(80, 1, 1, 1, path, (uint32_t)path_len);
    if (pre != 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid portal path"));
    }

    znp_ap_t ap;
    memset(&ap, 0, sizeof(ap));
    int ap_rc = svc->ap_query(svc_ctx, info.slot, info.owner_generation, &ap);
    if (ap_rc != 0) {
        raise_portal(ZNP_E_IO);
    }
    int32_t check = znx_portal_check_enable(port < 0 || port > 65535 ? 0u : (uint32_t)port, 1, 1,
                                            ap.active ? 1u : 0u, path, (uint32_t)path_len);
    if (check != 0) {
        raise_portal(check);
    }

    zn_identity_t identity;
    memset(&identity, 0, sizeof(identity));
    identity.vm_epoch = ap.vm_epoch;
    identity.generation = ap.generation;
    identity.interface_epoch = ap.interface_epoch;
    identity.index = ap.index;
    identity.slot = ap.slot;
    identity.reserved = 0;

    s = zno_port_lock();
    if (P.active || P.enabling || P.tearing) {
        zno_port_unlock(s);
        raise_portal(ZNP_E_STATE);
    }
    P.enabling = true;
    P.server_slot = info.server_slot;
    P.server_generation = info.server_generation;
    P.port = info.port;
    P.owner_slot = info.slot;
    P.owner_generation = info.owner_generation;
    P.portal_epoch = ap.interface_epoch;
    P.applied = ZNP_STEP_NONE;
    P.ap = ap;
    identity.sequence = new_sequence();
    P.identity = identity;
    zno_port_unlock(s);

    znp_steps_t done = ZNP_STEP_NONE;
    znp_error_t failure = 0;
    znp_steps_t failed_step = ZNP_STEP_NONE;

    // 1. Reserve the local HTTP endpoint (system conflict check).
    int port_rc = svc->port_acquire(svc_ctx, 80);
    if (port_rc != 0) {
        failure = ZNP_E_CONFLICT;
        failed_step = ZNP_STEP_PORT80;
    } else {
        done = znp_steps_add(done, ZNP_STEP_PORT80);
        // 2. Re-query the live AP state: the identity keeps the epoch captured
        // at enable time, while DNS open checks it against the current epoch.
        znp_ap_t current;
        memset(&current, 0, sizeof(current));
        int current_rc = svc->ap_query(svc_ctx, info.slot, info.owner_generation, &current);
        if (current_rc != 0) {
            failure = ZNP_E_IO;
            failed_step = ZNP_STEP_DNS;
        } else if (!current.active) {
            failure = ZNP_E_NO_AP;
            failed_step = ZNP_STEP_DNS;
        } else {
            // 3. Reserve UDP 53 and start the AP-only portal DNS responder.
            int dns_rc = svc->dns_open(svc_ctx, &identity, current.interface_epoch, ap.address,
                                       current.active);
            int32_t mapped = map_dns_status(dns_rc);
            if (mapped != 0) {
                failure = (znp_error_t)mapped;
                failed_step = ZNP_STEP_DNS;
            } else {
                done = znp_steps_add(done, ZNP_STEP_DNS);
                // 4. Switch DHCP to advertise the AP address as DNS.
                int dhcp_rc = svc->dhcp_dns(svc_ctx, true, ap.address);
                if (dhcp_rc != 0) {
                    failure = ZNP_E_IO;
                    failed_step = ZNP_STEP_DHCP;
                } else {
                    done = znp_steps_add(done, ZNP_STEP_DHCP);
                    // 5. Arm probe interception for this server.
                    int32_t cfg;
#ifdef ZNHT_TEST
                    s = zno_port_lock();
                    cfg = test_configure_failure;
                    test_configure_failure = 0;
                    zno_port_unlock(s);
                    if (cfg == 0) {
                        cfg = znx_portal_configure(path, (uint32_t)path_len);
                    }
#else
                    cfg = znx_portal_configure(path, (uint32_t)path_len);
#endif
                    if (cfg != 0) {
                        failure = (znp_error_t)cfg;
                        failed_step = ZNP_STEP_PROBES;
                    } else {
                        done = znp_steps_add(done, ZNP_STEP_PROBES);
                    }
                }
            }
        }
    }

    if (failure != 0) {
        znp_steps_t undo = znx_portal_rollback(done, failed_step);
        release_steps(undo);
        s = zno_port_lock();
        P.enabling = false;
        P.applied = ZNP_STEP_NONE;
        stats.rollbacks++;
        zno_port_unlock(s);
        raise_portal(failure);
    }

    s = zno_port_lock();
    P.enabling = false;
    P.active = true;
    P.applied = done;
    stats.enables++;
    zno_port_unlock(s);
    return mp_const_none;
}
MP_DEFINE_CONST_FUN_OBJ_KW(znpt_server_portal_obj, 1, znpt_server_portal);

int32_t znpt_request_hook(uint8_t server_slot, uint32_t server_generation, const uint8_t *method,
                          uint32_t method_len, const uint8_t *path, uint32_t path_len,
                          const uint8_t *host, uint32_t host_len, uint8_t *out, uint32_t cap) {
    // Called with the port lock held by znet_http_server.c.
    if (!P.active || P.server_slot != server_slot || P.server_generation != server_generation) {
        return 0;
    }
    int32_t n = znx_portal_classify(method, method_len, path, path_len, host, host_len, out, cap);
    if (n > 0) {
        stats.redirects++;
        return n;
    }
    if (n < 0) {
        stats.errors++;
        return 0;
    }
    return 0;
}

void znpt_server_closed(uint8_t server_slot, uint32_t server_generation) {
    // Called with the port lock held by znet_http_server.c.
    if (P.active && P.server_slot == server_slot && P.server_generation == server_generation) {
        (void)pending_teardown_locked(ZNP_TRIGGER_SERVER_CLOSE);
    }
}

void znpt_step(void) {
    // Service callbacks may only run on core 0. A teardown marked from core 1
    // (server close, finaliser, owner stop) stays pending for the next
    // core 0 znht_step().
    if (!zi_port_core0()) {
        return;
    }
    teardown_t td;
    bool have = false;
    uint32_t s = zno_port_lock();
    if (P.pending) {
        td.applied = P.applied;
        td.address = P.ap.address;
        P.pending = false;
        P.applied = ZNP_STEP_NONE;
        have = true;
    }
    zno_port_unlock(s);
    if (!have) {
        return;
    }
    release_steps(td.applied);
    s = zno_port_lock();
    P.tearing = false;
    stats.teardowns++;
    zno_port_unlock(s);
}

static void trigger_teardown(uint32_t trigger) {
    uint32_t s = zno_port_lock();
    bool marked = pending_teardown_locked(trigger);
    zno_port_unlock(s);
    if (marked) {
        znpt_step();
    }
}

void znpt_owner_stopped(uint8_t slot, uint32_t generation) {
    uint32_t s = zno_port_lock();
    bool match = P.active && P.owner_slot == slot && P.owner_generation == generation;
    if (match) {
        (void)pending_teardown_locked(ZNP_TRIGGER_OWNER_STOP);
    }
    zno_port_unlock(s);
    if (match) {
        znpt_step();
    }
}

void znpt_link_published(const zn_link_snapshot_t *snapshot) {
    if (snapshot == NULL) {
        return;
    }
    uint32_t s = zno_port_lock();
    bool doomed = false;
    if (P.active) {
        doomed = znx_portal_should_teardown(ZNP_TRIGGER_LINK_CHANGE, snapshot->mode,
                                             snapshot->phase, snapshot->interface_epoch,
                                             P.portal_epoch) != 0;
        if (doomed) {
            (void)pending_teardown_locked(ZNP_TRIGGER_LINK_CHANGE);
        }
    }
    zno_port_unlock(s);
    if (doomed) {
        znpt_step();
    }
}

void znpt_shutdown(void) {
    trigger_teardown(ZNP_TRIGGER_RESET);
    znpt_step();
    znx_portal_reset();
}

void znpt_reset(void) {
    trigger_teardown(ZNP_TRIGGER_RESET);
    znpt_step();
    uint32_t s = zno_port_lock();
    P.tearing = false;
    P.enabling = false;
    P.pending = false;
    P.applied = ZNP_STEP_NONE;
#ifdef ZNHT_TEST
    test_configure_failure = 0;
#endif
    memset(&stats, 0, sizeof(stats));
    zno_port_unlock(s);
    znx_portal_reset();
}

znp_stats_t znpt_stats(void) {
    uint32_t s = zno_port_lock();
    znp_stats_t copy = stats;
    zno_port_unlock(s);
    return copy;
}
