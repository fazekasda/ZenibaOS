// SPDX-License-Identifier: Apache-2.0
//
// The optional captive-style portal binding of `znet` (plan row N78). This
// file describes the guest API, the core 0 service it needs and the caller
// duties. `znet_portal.c` owns the portal transaction; the pure probe,
// Host-header, path, rollback and teardown decisions live in
// `firmware/src/net/portal.rs` through `znx_portal_*` in
// `firmware/src/net/ffi/portal.rs`.
//
// Guest API, added to Server when modznet/znet_http_server are built with
// `-DZNET_WITH_PORTAL` (which requires `-DZNET_WITH_HTTP_SERVER`). Both slots
// and either core may call it; the service callbacks always run on core 0.
//
//   Server.portal(path="/") -> PortalOp
//   Server.portal(None) -> PortalOp
//       Enables or disables local app serving and HTTP probe handling on this
//       server. The guest call validates its arguments and the preconditions
//       it can check from snapshots: the server must be live, owned by the
//       calling instance and bound to plain HTTP port 80 (already listening;
//       another listener on 80 is refused by http_listen with EADDRINUSE).
//       It then records one pending request under the port lock and returns a
//       PortalOp. Core 0 runs the request inside znht_step()/znpt_step().
//       A call made on core 0 also runs it before returning, so done() is
//       already true, but the object and its result behave the same as on
//       core 1. The AP claim is checked from the service snapshot on core 0
//       when the request runs.
//
//       The enable transaction atomically:
//         1. reserves port 80 and the system DNS port 53 (N77
//            zn_portal_dns, through the service),
//         2. starts the AP-only DNS responder with a fresh identity for the
//            current interface epoch,
//         3. switches DHCP to advertise the AP address as DNS, and
//         4. arms probe interception with `path` as the fixed local page.
//       Any failure releases every earlier step in reverse order. It never
//       binds or intercepts TLS port 443. Disable is idempotent.
//
//       Server.portal() rejects its arguments and preconditions synchronously
//       before returning an operation (or queueing a request):
//         ValueError        bad path: empty, no leading slash, query or
//                           fragment, whitespace/control, or > 255 bytes
//         TypeError         path is neither str nor bytes
//         OSError(EBADF)    server closed, belongs to another instance, or
//                           its slot generation was reused
//         OSError(EINVAL)   server is not listening on plain HTTP port 80
//         OSError(EBUSY)    a portal transition or request is already active
//         OSError(ENODEV)   no core 0 service is bound (enable only)
//         OSError(ENOMEM)   the bounded request table is full
//       The outcome of a queued request is raised by PortalOp.result():
//         OSError(EAGAIN)    still pending; poll done()
//         OSError(ECANCELED) cancel() or a cancelled operation
//         OSError(EADDRINUSE) port 80 or the DNS endpoint is busy
//         OSError(EPERM)     no active AP hotspot claim
//         OSError(EINVAL)    the DNS service rejected the request
//         OSError(EIO)       driver, DNS or DHCP service failure
//         OSError(EBADF)     server closed or owner stopped before it ran,
//                            or the owning slot generation was reused
//         OSError(ENODEV)    no service bound when the request ran
//       A bad path is never queued; the AP claim is checked from the service
//       snapshot on core 0 when the request runs.
//
//   PortalOp async operation object:
//       done() -> bool         True once result() may be called, or after
//                              cancel()/stale close. For a request queued off
//                              core 0 it stays False until the core 0 step.
//       result() -> None       Raises OSError(EAGAIN) while pending,
//                              OSError(ECANCELED) after cancel(), the mapped
//                              enable/disable OSError after failure, or
//                              returns None after success. A completed result
//                              is cached by the object.
//       cancel() -> None       While pending, drops the request before core 0
//                              can touch the service. While running, marks it
//                              to roll back and leave nothing enabled. After
//                              completion cancel() is a no-op.
//       close() -> None        Idempotent; releases the operation. Closing a
//                              pending operation cancels its request; a
//                              running one rolls back. The finaliser closes
//                              too.
//       closed                 Read-only bool.
//       A PortalOp answers only the owning instance generation. After a slot
//       generation is reused, an old object raises OSError(EBADF) and a
//       queued request is discarded rather than delivered to the new owner.
//       Closing the server, owner stop, reset/shutdown while a request is
//       pending complete it as EBADF/close and prevent any service call, so
//       nothing is left half-enabled.
//
//   Teardown also happens on server close/finaliser, owner stop, reset/
//   shutdown, an interface epoch change and any link change away from an up
//   hotspot. Close, finaliser, owner stop and link teardown may be called
//   from either core; their service calls are deferred to the next core 0
//   znht_step()/znpt_step().
//   The direct address is http://192.168.4.1/ (or the chosen path). Common
//       connectivity probes and foreign Host headers get 302 Found with that
//       fixed local Location built from the AP address, never from the
//       request Host. Local Host requests to the portal path and the app's
//       other routes still reach the app. A plain `GET /` on the local Host
//       redirects to a non-root portal path.
//
// Probe interception runs inside znet_http_server.c, before a REQUEST event
// is queued, through znpt_request_hook() under the port lock. It uses the
// Rust rules only and never calls the service.
//
// Service table (implemented by the core 0 network service or the host
// fixture). All calls run on core 0, never with the port lock held. Guest
// calls from either core only validate and queue requests; znpt_step() is
// the only path that calls the service for enable, disable and teardown and
// it returns while off core 0 (zi_port_core0()) so only znht_step()/core 0
// guest calls perform them.
//
//   ap_query(ctx, slot, generation, out)
//       Returns 0 with out->active true and the live AP claim's address
//       (network byte order in memory), interface epoch, VM epoch, process
//       generation, resource index and slot when `slot`/`generation` hold an
//       active hotspot claim. active false (or a nonzero return, treated as
//       an I/O failure) when not. It must reflect the current published link
//       state: after a mode switch away from an up hotspot or after an
//       interface epoch change it must report active false (or the new
//       interface epoch) for the new link state. A queued enable runs after
//       such a published change without an active portal to trigger
//       znpt_link_published() teardown, so the binding relies on this query
//       to refuse the request or re-anchor it in the current epoch.
//   port_acquire(ctx, port) / port_release(ctx, port)
//       Reserves the local HTTP endpoint (must detect a conflicting system
//       endpoint; returns 0 or ZNP_E_CONFLICT) and releases it. Only port 80
//       is ever passed; port 443 is never acquired.
//   dns_open(ctx, identity, interface_epoch, address, ap_active)
//       Starts the N77 responder (`zn_portal_dns_enable` with the identity
//       captured at enable time, the live current interface epoch queried
//       from the service, the AP address and ap_active) and returns
//       ZN_STATUS_OK or a negative status.
//   dns_close(ctx)
//       Stops the N77 responder and drops queued queries.
//   dhcp_dns(ctx, on, address)
//       Sets the N50 DHCP server's `send_dns` advertisement for the next
//       offer, acknowledgement and renewal; off when `on` is false. Returns
//       0 or a negative error.
//
// Caller duties of the runtime (N45/N79 wire them when the flag is enabled):
//  - znpt_bind() once at boot after the service table exists.
//  - znht_bind/znht_step/znht_reset/znht_shutdown/znht_owner_stopped call the
//    hooks in znet_http_server.c and znpt_step() when no port lock is held.
//  - znb_publish() calls znpt_link_published() for every new snapshot.
//  - znpt_reset() where znb_reset() runs; znpt_owner_stopped() beside the
//    runtime owner stop if the server teardown hook is not already reached.
//
// Nothing in this file is linked into either image while ZNET_WITH_PORTAL is
// off.

#ifndef ZENIBA_ZNET_PORTAL_H
#define ZENIBA_ZNET_PORTAL_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "py/obj.h"

#include "net_abi.h"
#include "znet_http_server.h"

// Enable transaction result codes. They match firmware/src/net/portal.rs.
// Errors and step masks are distinct types: an error code is negative and
// must never be passed to the rollback plan as a step bit.
typedef int32_t znp_error_t;
#define ZNP_E_INVAL      ((znp_error_t)-1)
#define ZNP_E_STATE      ((znp_error_t)-2)
#define ZNP_E_CLOSED     ((znp_error_t)-3)
#define ZNP_E_OWNER      ((znp_error_t)-4)
#define ZNP_E_NO_SERVICE ((znp_error_t)-5)
#define ZNP_E_NO_AP      ((znp_error_t)-6)
#define ZNP_E_CONFLICT   ((znp_error_t)-7)
#define ZNP_E_IO         ((znp_error_t)-8)

// Completed enable steps, as the Rust rollback plan uses them. A one-member
// struct is a distinct C type, so an error code cannot be passed as a step
// bit. The failed step is passed separately from `done`; ZNP_STEP_NONE has
// bits 0.
typedef struct {
    uint32_t bits;
} znp_steps_t;
_Static_assert(sizeof(znp_steps_t) == 4 && offsetof(znp_steps_t, bits) == 0,
               "znp_steps_t layout");
#define ZNP_STEP_NONE   ((znp_steps_t){0u})
#define ZNP_STEP_PORT80 ((znp_steps_t){1u})
#define ZNP_STEP_DNS    ((znp_steps_t){2u})
#define ZNP_STEP_DHCP   ((znp_steps_t){4u})
#define ZNP_STEP_PROBES ((znp_steps_t){8u})

static inline znp_steps_t znp_steps_add(znp_steps_t a, znp_steps_t b) {
    znp_steps_t out = { a.bits | b.bits };
    return out;
}

static inline bool znp_steps_has(znp_steps_t steps, znp_steps_t step) {
    return (steps.bits & step.bits) != 0u;
}

// Teardown triggers.
#define ZNP_TRIGGER_SERVER_CLOSE 1u
#define ZNP_TRIGGER_OWNER_STOP   2u
#define ZNP_TRIGGER_LINK_CHANGE  3u
#define ZNP_TRIGGER_RESET        4u
#define ZNP_TRIGGER_DISABLE      5u

typedef struct {
    bool active;
    uint32_t address;         // AP IPv4, network byte order in memory
    uint32_t interface_epoch; // current interface epoch
    uint32_t vm_epoch;
    uint32_t generation;      // process generation
    uint16_t index;           // DNS resource index
    uint8_t slot;             // owner process slot
    uint8_t reserved;
} znp_ap_t;

typedef struct {
    int (*ap_query)(void *ctx, uint8_t slot, uint32_t generation, znp_ap_t *out);
    int (*port_acquire)(void *ctx, uint16_t port);
    void (*port_release)(void *ctx, uint16_t port);
    int (*dns_open)(void *ctx, const zn_identity_t *identity, uint32_t interface_epoch,
                    uint32_t address, bool ap_active);
    int (*dns_close)(void *ctx);
    int (*dhcp_dns)(void *ctx, bool on, uint32_t address);
} znp_service_t;

// Counters, from reset.
typedef struct {
    uint32_t enables;      // successful enable transactions
    uint32_t rollbacks;    // failed enable transactions that rolled back
    uint32_t teardowns;    // completed active teardowns
    uint32_t redirects;    // probe/foreign requests answered with 302
    uint32_t server_closes;
    uint32_t owner_stops;
    uint32_t link_teardowns;
    uint32_t resets;
    uint32_t errors;       // service failures during teardown
} znp_stats_t;

// Binds the core 0 service. NULL unbinds.
void znpt_bind(const znp_service_t *service, void *ctx);
znp_stats_t znpt_stats(void);

// Server lifecycle hooks, called by znet_http_server.c. The *_closed hook is
// called with the port lock held and only marks the teardown; znpt_step()
// performs the service calls after the lock is released.
void znpt_server_closed(uint8_t server_slot, uint32_t server_generation);
// Request hook, called with the port lock held. Returns 0 to pass the request
// to the app, or the length of the fixed local Location written to out.
int32_t znpt_request_hook(uint8_t server_slot, uint32_t server_generation, const uint8_t *method,
                          uint32_t method_len, const uint8_t *path, uint32_t path_len,
                          const uint8_t *host, uint32_t host_len, uint8_t *out, uint32_t cap);

// Core 0 triggers, called without the port lock held. znpt_step() runs one
// batch of pending requests and deferred teardown; the trigger functions call
// it before returning. It is a no-op off core 0, leaving queued requests and
// teardown for the next core 0 znht_step().
void znpt_owner_stopped(uint8_t slot, uint32_t generation);
void znpt_link_published(const zn_link_snapshot_t *snapshot);
void znpt_reset(void);
void znpt_shutdown(void);
void znpt_step(void);

// Guest method object for Server.portal().
extern const mp_obj_fun_builtin_var_t znpt_server_portal_obj;

#ifdef ZNHT_TEST
// Test-only fault injection: makes the next enable transaction's probe
// configure step return `code` (0 clears the fault).
void znpt_test_fail_configure(znp_error_t code);
// Test-only interleaving hook: called with the port lock held after a
// Server.portal() request has been validated and before it is published.
// NULL clears it.
void znpt_test_set_publication_hook(void (*hook)(void *), void *ctx);
#endif

#endif // ZENIBA_ZNET_PORTAL_H
