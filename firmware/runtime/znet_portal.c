// SPDX-License-Identifier: Apache-2.0
//
// The optional captive-style portal binding of `znet` (N78). znet_portal.h
// describes the guest API, the PortalOp operation object, the service table
// and the lock order.
//
// Portal state shares the short port lock of zeniba_net_ops with the HTTP
// server. Service callbacks never run with that lock held and never run off
// core 0: a guest call from either core validates its arguments, records a
// request under the port lock and returns a PortalOp; core 0 runs the
// request in znpt_step(). An enable transaction reserves the port, releases
// the lock for the DNS and DHCP calls, and records progress; a teardown marks
// the state inactive under the lock and runs the release calls in znpt_step()
// after unlocking.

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
#define ZNP_PATH_MAX 255u
#define ZNP_PATH_BUF 256u
#define ZNP_REQ_SLOTS 8u

// Request states in the bounded table the PortalOp objects observe.
#define ZNP_REQ_FREE 0u
#define ZNP_REQ_PENDING 1u
#define ZNP_REQ_RUNNING 2u
#define ZNP_REQ_DONE 3u

#define ZNP_KIND_ENABLE 1u
#define ZNP_KIND_DISABLE 2u

typedef struct {
    uint8_t state;
    uint8_t kind;
    uint8_t owner_slot;
    uint8_t server_slot;
    bool cancelled; // cancel, server close or owner stop while pending/running
    bool abandoned; // the PortalOp was closed or finalised
    uint32_t id;
    uint32_t owner_generation;
    uint32_t server_generation;
    uint16_t port;
    int32_t result; // ZNP_E_* once ZNP_REQ_DONE
} znp_req_t;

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
    // At most one live (PENDING or RUNNING) request exists at a time, so the
    // enable path is stored once here. Completed records carry only the
    // result the matching PortalOp still has to observe.
    znp_req_t reqs[ZNP_REQ_SLOTS];
    uint8_t req_path[ZNP_PATH_BUF];
    uint16_t req_path_len;
} portal_t;

typedef struct {
    mp_obj_base_t base;
    uint32_t id;
    uint32_t owner_generation;
    int32_t result;
    uint8_t owner_slot;
    bool closed;
    bool cancelled;
    bool has_result;
    bool stale;
} znp_op_t;

static const znp_service_t *service;
static void *service_ctx;
static portal_t P;
static uint32_t next_identity_sequence;
static uint32_t next_request_id;
static znp_stats_t stats;
#ifdef ZNHT_TEST
static znp_error_t test_configure_failure;
static void (*test_publication_hook)(void *);
static void *test_publication_hook_ctx;
void znpt_test_fail_configure(znp_error_t code) {
    uint32_t s = zno_port_lock();
    test_configure_failure = code;
    zno_port_unlock(s);
}
void znpt_test_set_publication_hook(void (*hook)(void *), void *ctx) {
    test_publication_hook = hook;
    test_publication_hook_ctx = ctx;
}
static void run_publication_hook(void) {
    if (test_publication_hook != NULL) {
        test_publication_hook(test_publication_hook_ctx);
    }
}
#else
#define run_publication_hook() ((void)0)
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

static uint32_t new_request_id(void) {
    next_request_id = next_request_id + 1u;
    if (next_request_id == 0) {
        next_request_id = 1;
    }
    return next_request_id;
}

static znp_req_t *find_req_locked(uint32_t id) {
    if (id == 0) {
        return NULL;
    }
    for (uint32_t i = 0; i < ZNP_REQ_SLOTS; ++i) {
        if (P.reqs[i].state != ZNP_REQ_FREE && P.reqs[i].id == id) {
            return &P.reqs[i];
        }
    }
    return NULL;
}

static znp_req_t *alloc_req_locked(void) {
    for (uint32_t i = 0; i < ZNP_REQ_SLOTS; ++i) {
        if (P.reqs[i].state == ZNP_REQ_FREE) {
            memset(&P.reqs[i], 0, sizeof(P.reqs[i]));
            return &P.reqs[i];
        }
    }
    return NULL;
}

static void clear_req_locked(znp_req_t *r) {
    memset(r, 0, sizeof(*r));
    r->state = ZNP_REQ_FREE;
}

static bool any_live_request_locked(void) {
    for (uint32_t i = 0; i < ZNP_REQ_SLOTS; ++i) {
        if (P.reqs[i].state == ZNP_REQ_PENDING || P.reqs[i].state == ZNP_REQ_RUNNING) {
            return true;
        }
    }
    return false;
}

static void complete_req_locked(znp_req_t *r, int32_t result) {
    r->state = ZNP_REQ_DONE;
    r->result = result;
    r->cancelled = false;
    if (r->abandoned) {
        clear_req_locked(r);
    }
}

static void cancel_pending_for_server_locked(uint8_t server_slot, uint32_t server_generation,
                                             int32_t result) {
    for (uint32_t i = 0; i < ZNP_REQ_SLOTS; ++i) {
        znp_req_t *r = &P.reqs[i];
        if (r->server_slot != server_slot || r->server_generation != server_generation) {
            continue;
        }
        if (r->state == ZNP_REQ_PENDING) {
            complete_req_locked(r, result);
        } else if (r->state == ZNP_REQ_RUNNING) {
            r->cancelled = true;
        }
    }
}

static void cancel_pending_for_owner_locked(uint8_t owner_slot, uint32_t owner_generation,
                                            int32_t result) {
    for (uint32_t i = 0; i < ZNP_REQ_SLOTS; ++i) {
        znp_req_t *r = &P.reqs[i];
        if (r->owner_slot != owner_slot || r->owner_generation != owner_generation) {
            continue;
        }
        if (r->state == ZNP_REQ_PENDING) {
            complete_req_locked(r, result);
        } else if (r->state == ZNP_REQ_RUNNING) {
            r->cancelled = true;
        }
    }
}

static void cancel_all_requests_locked(int32_t result) {
    for (uint32_t i = 0; i < ZNP_REQ_SLOTS; ++i) {
        znp_req_t *r = &P.reqs[i];
        if (r->state == ZNP_REQ_PENDING) {
            complete_req_locked(r, result);
        } else if (r->state == ZNP_REQ_RUNNING) {
            r->cancelled = true;
        }
    }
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

static void finish_teardown(const teardown_t *td) {
    release_steps(td->applied);
    uint32_t s = zno_port_lock();
    P.tearing = false;
    stats.teardowns++;
    zno_port_unlock(s);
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

// ---- PortalOp async operation object --------------------------------------

extern const mp_obj_type_t znp_op_type;

static bool current_instance(uint8_t *slot, uint32_t *generation) {
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        zi_port_bound(slot, generation);
        nlr_pop();
        return true;
    }
    return false;
}

static bool op_owner_ok(const znp_op_t *op) {
    uint8_t slot;
    uint32_t generation;
    return !current_instance(&slot, &generation) ||
           (slot == op->owner_slot && generation == op->owner_generation);
}

static znp_op_t *live_op(mp_obj_t self_in) {
    znp_op_t *op = MP_OBJ_TO_PTR(self_in);
    if (op->closed || !op_owner_ok(op)) {
        mp_raise_OSError(MP_EBADF);
    }
    return op;
}

// Copies a completed result into the op exactly once and frees its request
// record. Pending or running records stay in the table for configuration or
// cancellation until core 0 completes them.
static void op_observe(znp_op_t *op) {
    if (op->closed || op->cancelled || op->has_result || op->stale || op->id == 0) {
        return;
    }
    uint8_t state = ZNP_REQ_FREE;
    int32_t result = 0;
    uint32_t s = zno_port_lock();
    znp_req_t *r = find_req_locked(op->id);
    if (r != NULL && r->owner_slot == op->owner_slot &&
        r->owner_generation == op->owner_generation) {
        state = r->state;
        if (state == ZNP_REQ_DONE) {
            result = r->result;
            clear_req_locked(r);
        }
    }
    zno_port_unlock(s);
    if (state == ZNP_REQ_DONE) {
        op->result = result;
        op->has_result = true;
        op->id = 0;
    } else if (state == ZNP_REQ_FREE) {
        op->stale = true;
        op->id = 0;
    }
}

// Closes or finalises an op without raising. A pending request is dropped
// before core 0 can run it; a running request is marked cancelled and
// abandoned so its transaction rolls back.
static void release_op(znp_op_t *op) {
    if (op->closed) {
        return;
    }
    op->closed = true;
    if (op->id == 0) {
        return;
    }
    uint32_t s = zno_port_lock();
    znp_req_t *r = find_req_locked(op->id);
    if (r != NULL && r->owner_slot == op->owner_slot &&
        r->owner_generation == op->owner_generation) {
        if (r->state == ZNP_REQ_PENDING) {
            clear_req_locked(r);
        } else if (r->state == ZNP_REQ_RUNNING) {
            r->cancelled = true;
            r->abandoned = true;
        } else if (r->state == ZNP_REQ_DONE) {
            clear_req_locked(r);
        }
    }
    op->id = 0;
    zno_port_unlock(s);
}

static mp_obj_t op_done(mp_obj_t self_in) {
    znp_op_t *op = live_op(self_in);
    op_observe(op);
    return mp_obj_new_bool(op->cancelled || op->has_result || op->stale);
}
static MP_DEFINE_CONST_FUN_OBJ_1(op_done_obj, op_done);

static mp_obj_t op_result(mp_obj_t self_in) {
    znp_op_t *op = live_op(self_in);
    if (op->cancelled) {
        mp_raise_OSError(MP_ECANCELED);
    }
    op_observe(op);
    if (op->cancelled) {
        mp_raise_OSError(MP_ECANCELED);
    }
    if (op->has_result) {
        if (op->result != 0) {
            raise_portal(op->result);
        }
        return mp_const_none;
    }
    if (op->stale) {
        raise_portal(ZNP_E_CLOSED);
    }
    mp_raise_OSError(MP_EAGAIN);
}
static MP_DEFINE_CONST_FUN_OBJ_1(op_result_obj, op_result);

static mp_obj_t op_cancel(mp_obj_t self_in) {
    znp_op_t *op = live_op(self_in);
    if (op->cancelled) {
        return mp_const_none;
    }
    op_observe(op);
    if (op->cancelled || op->has_result || op->stale) {
        return mp_const_none;
    }
    uint32_t s = zno_port_lock();
    znp_req_t *r = find_req_locked(op->id);
    if (r != NULL && r->owner_slot == op->owner_slot &&
        r->owner_generation == op->owner_generation) {
        if (r->state == ZNP_REQ_PENDING) {
            clear_req_locked(r);
        } else if (r->state == ZNP_REQ_RUNNING) {
            r->cancelled = true;
            r->abandoned = true;
        } else if (r->state == ZNP_REQ_DONE) {
            clear_req_locked(r);
        }
    }
    op->cancelled = true;
    op->id = 0;
    zno_port_unlock(s);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(op_cancel_obj, op_cancel);

static mp_obj_t op_close(mp_obj_t self_in) {
    znp_op_t *op = live_op(self_in);
    release_op(op);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(op_close_obj, op_close);

static mp_obj_t op_del(mp_obj_t self_in) {
    release_op(MP_OBJ_TO_PTR(self_in));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(op_del_obj, op_del);

static void op_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest) {
    if (dest[0] != MP_OBJ_NULL) {
        return;
    }
    znp_op_t *op = MP_OBJ_TO_PTR(self_in);
    if (attr == MP_QSTR_closed) {
        dest[0] = mp_obj_new_bool(op->closed);
        return;
    }
    dest[1] = MP_OBJ_SENTINEL;
}

static const mp_rom_map_elem_t op_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR_done), MP_ROM_PTR(&op_done_obj) },
    { MP_ROM_QSTR(MP_QSTR_result), MP_ROM_PTR(&op_result_obj) },
    { MP_ROM_QSTR(MP_QSTR_cancel), MP_ROM_PTR(&op_cancel_obj) },
    { MP_ROM_QSTR(MP_QSTR_close), MP_ROM_PTR(&op_close_obj) },
    { MP_ROM_QSTR(MP_QSTR___del__), MP_ROM_PTR(&op_del_obj) },
};
static MP_DEFINE_CONST_DICT(op_locals, op_locals_table);

MP_DEFINE_CONST_OBJ_TYPE(
    znp_op_type,
    MP_QSTR_PortalOp,
    MP_TYPE_FLAG_NONE,
    attr, op_attr,
    locals_dict, &op_locals
    );

// ---- core 0 transaction and step ------------------------------------------

static void run_enable(uint32_t id, uint8_t owner_slot, uint32_t owner_generation,
                       uint8_t server_slot, uint32_t server_generation, uint16_t port,
                       const uint8_t *path, uint16_t path_len) {
    uint32_t s = zno_port_lock();
    znp_req_t *req = find_req_locked(id);
    if (req == NULL || req->state != ZNP_REQ_RUNNING) {
        P.enabling = false;
        zno_port_unlock(s);
        return;
    }
    if (req->cancelled) {
        complete_req_locked(req, ZNP_E_CLOSED);
        P.enabling = false;
        zno_port_unlock(s);
        return;
    }
    // Revalidate under the port lock before any service call: a request
    // published just before its server closed or its owner stopped must not
    // enable a portal for a dead server generation.
    if (!znht_server_live_locked(server_slot, server_generation, owner_slot, owner_generation)) {
        complete_req_locked(req, ZNP_E_CLOSED);
        P.enabling = false;
        zno_port_unlock(s);
        return;
    }
    const znp_service_t *svc = service;
    void *svc_ctx = service_ctx;
    zno_port_unlock(s);

    if (svc == NULL || svc->ap_query == NULL || svc->port_acquire == NULL ||
        svc->port_release == NULL || svc->dns_open == NULL || svc->dns_close == NULL ||
        svc->dhcp_dns == NULL) {
        s = zno_port_lock();
        req = find_req_locked(id);
        if (req != NULL && req->state == ZNP_REQ_RUNNING) {
            complete_req_locked(req, ZNP_E_NO_SERVICE);
        }
        P.enabling = false;
        zno_port_unlock(s);
        return;
    }

    znp_ap_t ap;
    memset(&ap, 0, sizeof(ap));
    int ap_rc = svc->ap_query(svc_ctx, owner_slot, owner_generation, &ap);
    if (ap_rc != 0) {
        s = zno_port_lock();
        req = find_req_locked(id);
        if (req != NULL && req->state == ZNP_REQ_RUNNING) {
            complete_req_locked(req, ZNP_E_IO);
        }
        P.enabling = false;
        zno_port_unlock(s);
        return;
    }
    int32_t check = znx_portal_check_enable(port, 1, 1, ap.active ? 1u : 0u, path,
                                            (uint32_t)path_len);
    if (check != 0) {
        s = zno_port_lock();
        req = find_req_locked(id);
        if (req != NULL && req->state == ZNP_REQ_RUNNING) {
            complete_req_locked(req, check);
        }
        P.enabling = false;
        zno_port_unlock(s);
        return;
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
    req = find_req_locked(id);
    if (req == NULL || req->state != ZNP_REQ_RUNNING || req->cancelled) {
        if (req != NULL && req->state == ZNP_REQ_RUNNING) {
            complete_req_locked(req, ZNP_E_CLOSED);
        }
        P.enabling = false;
        zno_port_unlock(s);
        return;
    }
    P.server_slot = server_slot;
    P.server_generation = server_generation;
    P.port = port;
    P.owner_slot = owner_slot;
    P.owner_generation = owner_generation;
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
        int current_rc = svc->ap_query(svc_ctx, owner_slot, owner_generation, &current);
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
        req = find_req_locked(id);
        if (req != NULL && req->state == ZNP_REQ_RUNNING) {
            complete_req_locked(req, failure);
        }
        P.enabling = false;
        P.applied = ZNP_STEP_NONE;
        stats.rollbacks++;
        zno_port_unlock(s);
        return;
    }

    // Commit only if the request was neither cancelled nor abandoned (server
    // close, owner stop, cancel or op close) while the service calls ran.
    bool cancelled;
    s = zno_port_lock();
    req = find_req_locked(id);
    cancelled = req == NULL || req->state != ZNP_REQ_RUNNING || req->cancelled;
    if (!cancelled) {
        P.enabling = false;
        P.active = true;
        P.applied = done;
        stats.enables++;
        complete_req_locked(req, 0);
    }
    zno_port_unlock(s);
    if (cancelled) {
        if (znp_steps_has(done, ZNP_STEP_PROBES)) {
            znx_portal_disable();
        }
        znp_steps_t undo = znx_portal_rollback(done, ZNP_STEP_NONE);
        release_steps(undo);
        s = zno_port_lock();
        req = find_req_locked(id);
        if (req != NULL && req->state == ZNP_REQ_RUNNING) {
            complete_req_locked(req, ZNP_E_CLOSED);
        }
        P.enabling = false;
        P.applied = ZNP_STEP_NONE;
        stats.rollbacks++;
        zno_port_unlock(s);
    }
}

static void run_disable(uint32_t id, uint8_t server_slot, uint32_t server_generation) {
    teardown_t td;
    bool have = false;
    uint32_t s = zno_port_lock();
    znp_req_t *req = find_req_locked(id);
    if (req == NULL || req->state != ZNP_REQ_RUNNING) {
        zno_port_unlock(s);
        return;
    }
    if (req->cancelled) {
        complete_req_locked(req, ZNP_E_CLOSED);
        zno_port_unlock(s);
        return;
    }
    if (P.active && P.server_slot == server_slot &&
        P.server_generation == server_generation) {
        (void)pending_teardown_locked(ZNP_TRIGGER_DISABLE);
        if (P.pending) {
            td.applied = P.applied;
            td.address = P.ap.address;
            P.pending = false;
            P.applied = ZNP_STEP_NONE;
            have = true;
        }
    }
    zno_port_unlock(s);
    if (have) {
        finish_teardown(&td);
    }
    s = zno_port_lock();
    req = find_req_locked(id);
    if (req != NULL && req->state == ZNP_REQ_RUNNING) {
        complete_req_locked(req, 0);
    }
    zno_port_unlock(s);
}

// Runs one pending request. Returns true when a request was taken.
static bool process_pending_request(void) {
    uint32_t s = zno_port_lock();
    znp_req_t *pick = NULL;
    for (uint32_t i = 0; i < ZNP_REQ_SLOTS; ++i) {
        if (P.reqs[i].state == ZNP_REQ_PENDING) {
            pick = &P.reqs[i];
            break;
        }
    }
    if (pick == NULL) {
        zno_port_unlock(s);
        return false;
    }
    uint32_t id = pick->id;
    uint8_t kind = pick->kind;
    uint8_t owner_slot = pick->owner_slot;
    uint8_t server_slot = pick->server_slot;
    uint16_t port = pick->port;
    uint32_t owner_generation = pick->owner_generation;
    uint32_t server_generation = pick->server_generation;
    uint8_t path[ZNP_PATH_BUF];
    uint16_t path_len = 0;
    if (kind == ZNP_KIND_ENABLE) {
        path_len = P.req_path_len;
        if (path_len > ZNP_PATH_MAX) {
            path_len = ZNP_PATH_MAX;
        }
        memcpy(path, P.req_path, path_len);
    }
    pick->state = ZNP_REQ_RUNNING;
    if (kind == ZNP_KIND_ENABLE) {
        P.enabling = true;
    }
    zno_port_unlock(s);
    if (kind == ZNP_KIND_ENABLE) {
        run_enable(id, owner_slot, owner_generation, server_slot, server_generation, port, path,
                   path_len);
    } else {
        run_disable(id, server_slot, server_generation);
    }
    return true;
}

static bool process_teardown_once(void) {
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
        return false;
    }
    finish_teardown(&td);
    return true;
}

// Server.portal(path="/") enables; Server.portal(None) disables. Both queue a
// core 0 request and return a PortalOp; on core 0 znpt_step() runs it before
// returning, so done() is already true. Validation, the state checks and
// publication all share one port-lock section; the op is allocated first and
// abandoned on refusal.
static mp_obj_t znpt_server_portal(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum { ARG_path };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_path, MP_ARG_OBJ, { .u_obj = MP_OBJ_NULL } },
    };
    mp_arg_val_t a[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args - 1, pos_args + 1, kw_args, MP_ARRAY_SIZE(allowed), allowed, a);
    mp_obj_t self = pos_args[0];

    bool disable = a[ARG_path].u_obj != MP_OBJ_NULL && a[ARG_path].u_obj == mp_const_none;
    const uint8_t *path = (const uint8_t *)"/";
    size_t path_len = 1;
    bool type_invalid = false;
    if (!disable && a[ARG_path].u_obj != MP_OBJ_NULL) {
        if (!mp_obj_is_str_or_bytes(a[ARG_path].u_obj)) {
            type_invalid = true;
        } else {
            GET_STR_DATA_LEN(a[ARG_path].u_obj, data, n);
            path = data;
            path_len = n;
        }
    }

    znp_op_t *op = mp_obj_malloc_with_finaliser(znp_op_t, &znp_op_type);
    op->id = 0;
    op->owner_slot = 0;
    op->owner_generation = 0;
    op->result = 0;
    op->closed = false;
    op->cancelled = false;
    op->has_result = false;
    op->stale = false;

    bool queued = false;
    bool path_invalid = false;
    bool enomem = false;
    int32_t refusal = 0;

    uint32_t s = zno_port_lock();
    znht_server_info_t info;
    bool owned = false;
    if (!znht_server_query_locked(self, &info, &owned) || !owned || !info.open) {
        refusal = ZNP_E_CLOSED;
    } else if (type_invalid) {
        // Raised as TypeError below, after releasing the lock.
    } else {
        op->owner_slot = info.slot;
        op->owner_generation = info.owner_generation;
        if (disable) {
            if (any_live_request_locked() || P.enabling) {
                refusal = ZNP_E_STATE;
            } else if (P.active && P.server_slot == info.server_slot &&
                       P.server_generation == info.server_generation) {
                run_publication_hook();
                znp_req_t *r = alloc_req_locked();
                if (r == NULL) {
                    enomem = true;
                } else {
                    r->state = ZNP_REQ_PENDING;
                    r->kind = ZNP_KIND_DISABLE;
                    r->owner_slot = info.slot;
                    r->owner_generation = info.owner_generation;
                    r->server_slot = info.server_slot;
                    r->server_generation = info.server_generation;
                    r->port = 0;
                    r->id = new_request_id();
                    op->id = r->id;
                    queued = true;
                }
            } else {
                op->has_result = true;
            }
        } else if (path_len > ZNP_PATH_MAX ||
                   znx_portal_check_enable(80, 1, 1, 1, path, (uint32_t)path_len) != 0) {
            path_invalid = true;
        } else {
            int32_t check = znx_portal_check_enable((uint32_t)info.port, 1, 1, 1, path,
                                                    (uint32_t)path_len);
            if (check != 0) {
                refusal = check;
            } else if (P.active || P.enabling || P.tearing || any_live_request_locked()) {
                refusal = ZNP_E_STATE;
            } else {
                const znp_service_t *svc = service;
                if (svc == NULL || svc->ap_query == NULL || svc->port_acquire == NULL ||
                    svc->port_release == NULL || svc->dns_open == NULL || svc->dns_close == NULL ||
                    svc->dhcp_dns == NULL) {
                    refusal = ZNP_E_NO_SERVICE;
                } else {
                    run_publication_hook();
                    znp_req_t *r = alloc_req_locked();
                    if (r == NULL) {
                        enomem = true;
                    } else {
                        memcpy(P.req_path, path, path_len);
                        P.req_path_len = (uint16_t)path_len;
                        r->state = ZNP_REQ_PENDING;
                        r->kind = ZNP_KIND_ENABLE;
                        r->owner_slot = info.slot;
                        r->owner_generation = info.owner_generation;
                        r->server_slot = info.server_slot;
                        r->server_generation = info.server_generation;
                        r->port = (uint16_t)info.port;
                        r->id = new_request_id();
                        op->id = r->id;
                        queued = true;
                    }
                }
            }
        }
    }
    zno_port_unlock(s);

    if (refusal != 0 || path_invalid || type_invalid || enomem) {
        // Never returned to the app: mark the operation inert so a later
        // finaliser cannot touch a request record.
        op->closed = true;
        op->id = 0;
        if (refusal != 0) {
            raise_portal(refusal);
        }
        if (path_invalid) {
            mp_raise_ValueError(MP_ERROR_TEXT("invalid portal path"));
        }
        if (type_invalid) {
            mp_raise_TypeError(MP_ERROR_TEXT("str or bytes expected"));
        }
        mp_raise_OSError(MP_ENOMEM);
    }

    // On core 0 this runs the request before returning; on core 1 znpt_step()
    // returns without touching the service and the next core 0 step runs it.
    if (queued) {
        znpt_step();
    }
    return MP_OBJ_FROM_PTR(op);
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
    // Pending requests belong to this exact server generation. Closing it
    // completes them as EBADF and marks a running one to roll back so the
    // next core 0 step cannot enable a server that is already gone.
    cancel_pending_for_server_locked(server_slot, server_generation, ZNP_E_CLOSED);
}

void znpt_step(void) {
    // Service callbacks may only run on core 0. Requests queued from core 1
    // and teardown marked from either core stay pending for core 0.
    if (!zi_port_core0()) {
        return;
    }
    for (;;) {
        bool did = false;
        if (process_teardown_once()) {
            did = true;
        }
        if (process_pending_request()) {
            did = true;
        }
        if (!did) {
            break;
        }
    }
}

void znpt_owner_stopped(uint8_t slot, uint32_t generation) {
    uint32_t s = zno_port_lock();
    bool touched = false;
    if (P.active && P.owner_slot == slot && P.owner_generation == generation) {
        touched = pending_teardown_locked(ZNP_TRIGGER_OWNER_STOP);
    }
    cancel_pending_for_owner_locked(slot, generation, ZNP_E_CLOSED);
    zno_port_unlock(s);
    if (touched) {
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
    uint32_t s = zno_port_lock();
    cancel_all_requests_locked(ZNP_E_CLOSED);
    if (P.active) {
        (void)pending_teardown_locked(ZNP_TRIGGER_RESET);
    }
    zno_port_unlock(s);
    znpt_step();
    znx_portal_reset();
}

void znpt_reset(void) {
    uint32_t s = zno_port_lock();
    cancel_all_requests_locked(ZNP_E_CLOSED);
    if (P.active) {
        (void)pending_teardown_locked(ZNP_TRIGGER_RESET);
    }
    zno_port_unlock(s);
    znpt_step();
    s = zno_port_lock();
    P.active = false;
    P.tearing = false;
    P.enabling = false;
    P.pending = false;
    P.applied = ZNP_STEP_NONE;
    memset(P.reqs, 0, sizeof(P.reqs));
    P.req_path_len = 0;
    memset(P.req_path, 0, sizeof(P.req_path));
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
