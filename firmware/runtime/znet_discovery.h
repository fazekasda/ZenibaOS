// SPDX-License-Identifier: Apache-2.0
//
// The mDNS / DNS-SD discovery binding of `znet` (plan row N76). This file
// describes the guest API, the port hooks it needs, the lwIP modules it
// drives and the caller duties. `znet_discovery.c` is the binding; it calls
// the N74 publication module (`firmware/net/mdns_publish.c`) and the N75
// browse module (`firmware/net/mdns_browse.c`) on core 0 with the port (lwIP)
// lock held, and owns the tables of both. Design "Discovery" in
// docs/network-design.md.
//
// Guest API, added to `znet` and to the HTTP server's Server when modznet.c
// is built with `-DZNET_WITH_DISCOVERY` (which requires
// `-DZNET_WITH_HTTP_SERVER`):
//
//   Server.advertise(name, service_type, txt=None) -> None
//       Publishes one DNS-SD service through N74 for this server's listener
//       and port. `name` is the instance name (1 to 60 printable ASCII bytes,
//       no '.', no leading or trailing space). `service_type` is the service
//       type of the listener: `_http` or the design example's `_http._tcp`.
//       The `._tcp` suffix is accepted and kept out of the wire type; a
//       `._udp` suffix is refused (only TCP services are supported). `txt` is
//       None for an empty TXT, a dict of str keys and str, bytes or None
//       values, a sequence of `key` or `key=value` str/bytes items, or raw
//       DNS-SD wire-form bytes. The N74 limits apply: at most 4 items, 128
//       bytes in all, 63 bytes per item, key 1 to 9 characters, no duplicate
//       key in any case, a key without '=' is allowed.
//       The advertisement belongs to the calling instance and to this server:
//       closing the server (or dropping it), the owner stopping, a VM reset,
//       a new server generation, a changed interface epoch or netif, or the
//       listener ending withdraws it. `Server.withdraw()` withdraws it
//       explicitly.
//   Server.withdraw() -> None
//       Withdraws this server's advertisement. Idempotent: no-op when this
//       server has none. Another instance raises OSError(EBADF).
//   Server.advertisement -> (name, state) or None
//       Current advertisement of this server, or None when it has none (never
//       advertised, withdrawn, failed or closed). `name` is the instance name
//       lwIP uses (after any collision rename) and `state` is "pending" while
//       the core 0 start is queued, "probing" while lwIP probes and
//       "announced" once probing succeeded. Reading it recovers a dropped
//       ADVERTISED or RENAMED data event.
//   znet.browse(service_type) -> Browse
//       Starts one browse for `service_type` (`_http` or `_http._tcp`, TCP
//       only) owned by the calling instance. The service marker is validated
//       like N74: '_' and 1 to 14 lower-case letters, digits or '-'. At most
//       ZND_BROWSE_MAX (2, the N75 table) browses exist at once, one per
//       owner; a second browse for the same owner raises OSError(EBUSY), a
//       third table entry OSError(ENOMEM). The discovery host check raises
//       the N75 MDNS_MAX_REQUESTS limit to 40 in its lwipopts.h (one PTR plus
//       instance and host queries for the bounded entries); an image that
//       enables browsing must size MDNS_MAX_REQUESTS the same way.
//   Browse.service_type, Browse.sequence, Browse.overflow, Browse.count,
//   Browse.closed
//       Read-only attributes. `service_type` is the normalised base type
//       (e.g. `_http`); `sequence`, `overflow` and `count` mirror the last
//       N75 snapshot of this browse.
//   Browse.results() -> list
//       A snapshot of the browse's bounded table: a new list of tuples
//       `(instance, host, port, address, txt)`, one per live instance:
//         instance  str, the DNS-SD instance name
//         host      str, the SRV target label, "" until SRV is resolved
//         port      int, the SRV port, 0 until SRV is resolved
//         address   str dotted IPv4, or None until A is resolved
//         txt       bytes, the DNS-SD wire-form TXT, b"" when absent
//       The snapshot is the binding's mirror of the N75 table, updated on
//       core 0 in znd_step(); it never enters the lwIP lock itself, so any
//       core may call it.
//   Browse.close()
//       Cancels the browse and its lwIP searches, queues one CLOSED event for
//       the owner and releases the browse slot for a new browse. Idempotent.
//       The context manager and the finaliser close the browse too; the
//       finaliser is silent (no CLOSED event). Any call on a Browse of
//       another instance raises OSError(EBADF).
//   znet.CLOSED
//       Event kind shared with the HTTP server (ZNHT_EVENT_CLOSED = 4). A
//       Browse's close and a browse start or core 0 step that ended with an
//       error use it with the Browse as `source` and None as `value`.
//
// Events, appended to the record list of znet.events() by znd_append_events()
// (called from modznet.c's znet_events). Every record keeps the
// (source, kind, value, error) shape; `error` is 0 or a negative
// ZN_STATUS_* value like the link record of modznet.h.
//
//   source = the Server object:
//   znet.ADVERTISED (8)          value = the name lwIP announced, error 0
//       Probing finished without a conflict; the service is announced.
//   znet.RENAMED (9)             value = the new instance name, error 0
//       A name collision renamed the instance; lwIP probes the new name.
//   znet.ADVERTISE_FAILED (10)   value = the last name tried, error = cause
//       Eight collisions removed the service, or the core 0 publication
//       failed (for example OSError(EBADF) when the listener had ended).
//       The advertisement is gone and may be registered again.
//   znet.WITHDRAWN (11)          value = the last name, error 0
//       An interface epoch or netif change, or a vanished listener, withdrew
//       the advertisement. Server close, owner stop and explicit withdraw()
//       do not emit it; the HTTP server's CLOSED event or the call itself
//       tells the owner.
//
//   source = the Browse object:
//   znet.BROWSE_ADDED (12)       value = result tuple
//   znet.BROWSE_CHANGED (13)     value = result tuple
//   znet.BROWSE_OVERFLOW (15)    value = the new overflow count (int)
//   znet.BROWSE_REMOVED (14)     value = the instance name str
//       An entry was added, its visible data changed, the N75 table refused a
//       further instance, or the entry expired or said goodbye.
//   znet.BROWSE_INVALIDATED (16) value = None, error 0
//       The interface epoch, netif or address changed or the N75 browse was
//       invalidated; its results are cleared.
//   znet.CLOSED (4)              value = None, error 0 or a failure status
//       Browse.close(), a core 0 start failure, or a browse invalidated on
//       core 0. A normal close emits it with error 0.
//
// Delivered event guarantees. The queue of each owner slot holds
// ZND_EVENTS_MAX events. Every ending event (ADVERTISE_FAILED, WITHDRAWN,
// BROWSE_REMOVED, BROWSE_INVALIDATED and CLOSED) reserves its queue slot
// before the resource it ends can exist: one per advertisement, one per
// browse plus one per tracked browse entry. Ending events therefore never
// fail or get dropped when the queue is full of data events; data events
// (ADVERTISED, RENAMED, BROWSE_ADDED, BROWSE_CHANGED, BROWSE_OVERFLOW) are
// dropped and counted when no data room remains, and a browse entry is only
// tracked for removal events while a reservation is free (the snapshot still
// lists it). A batch znd_append_events() popped and then failed to build is
// requeued in full before the exception propagates.
//
// Errors raised synchronously by the guest calls:
//   ValueError/TypeError     bad name, service type or TXT; znet.browse()
//                            and advertise() with no bound instance
//   OSError(EBADF)           server closed or of another instance, stale
//                            server generation, or no live listener
//   OSError(ENODEV)          no discovery port bound, or no interface/address
//                            (a step failure for no interface carries
//                            ZN_STATUS_CLOSED in an event's error field)
//   OSError(ENOMEM)          capacity: the one service slot is held by another
//                            owner, the browse table is full, or the event
//                            queue has no room for a reservation
//   OSError(EBUSY)           this owner already advertises (or already
//                            browses)
//   OSError(EINVAL)/EIO      the service rejected the request or failed
// A call made on core 0 also runs the core 0 step before returning, so these
// failures are raised by the call itself. A call made on core 1 only checks
// the port lock's own state and the capacity reservations, then queues the
// mDNS work for the next znd_step(); a service failure arrives as an event
// (CLOSED with the negative ZN_STATUS_* in `error`) and the calling thread
// sees no exception.
//
// Port hooks (znd_port_t). The binding makes no decision about the network
// and holds no lwIP state of its own: it owns the zn_mdns_t and
// zn_mdns_browse_t tables and calls the N74 and N75 modules, which need the
// port (lwIP) lock and core 0. The runtime supplies:
//
//   lock(ctx) / unlock(ctx)
//       The port (lwIP) lock. Every mDNS module call and every read of the
//       interface state runs between them. Never taken while zno_port_lock()
//       is held, and never held across guest code.
//   vm_epoch(ctx)
//       The current VM epoch, nonzero. Used for the identity of each new
//       advertisement and browse.
//   interface_epoch(ctx)
//       The current interface epoch, nonzero while an interface with an
//       address is up, 0 when there is none. A value other than a record's
//       epoch withdraws the advertisement (N74 interface withdrawal) and
//       invalidates the browse (N75).
//   netif_index(ctx)
//       Index of the current lwIP netif (lwIP indices start at 1), 0 when
//       the interface or its address is absent. Also part of withdrawal.
//   listener_info(ctx, listener, out)
//       Fills `out` with the N54 listener record of a transport listener
//       token from the HTTP server's transport (zn_tcp_listen_info_t). False
//       when the token is not live. A record that is not OPEN, or whose
//       address does not match the netif, makes advertise() raise
//       OSError(EBADF); advertising is rechecked against it on each step.
//   on_core0(ctx)
//       True while the calling thread runs on core 0. znd_step() and every
//       mDNS call return early or are deferred off core 0.
//
// Caller duties of the runtime (N45 wires them when the flag is enabled;
// nothing is linked into either image while ZNET_WITH_DISCOVERY is off):
//  - znd_bind() once at boot, after the port's responder is initialised and
//    the default host name is known. NULL unbinds (after a reset).
//  - znd_step() from core 0 between dispatcher turns, with the same clock
//    that advances lwIP's timeouts (sys_check_timeouts) so the N75 timer and
//    N74 responder timers advance. Each call drains queued mDNS work, notices
//    epoch/address and listener changes, mirrors N75 state and queues events.
//    While no advertisement or browse exists it returns at once unless a
//    guest call, an mDNS signal callback, a link publication or a teardown
//    hook marked work; znd_step_pending() is true while such work exists or
//    a live advertisement or browse must be polled. Call it every pass or
//    whenever znd_step_pending() reports true.
//  - znd_link_published() from the published link snapshot (modznet.c calls
//    it), which marks a step pending when the interface epoch or phase
//    changes.
//  - znd_owner_stopped() beside znht_owner_stopped() and zo_stop_slot();
//    znd_shutdown() before a soft reset and znd_reset() when the VM starts or
//    the service restarts (beside znht_shutdown()/znht_reset()). These
//    withdraw or cancel the owner's records and clear its events; the step
//    performs the mDNS calls on core 0.
//  - znd_append_events() from znet.events() (modznet.c) with the room left in
//    the record list; also called with room 0 as the re-signal check.
//
// Threading and locks. Binding state, queues and reservations are guarded by
// zno_port_lock(), as in N68. Guest calls on either core validate and publish
// under one zno_port_lock() section and never call lwIP. Core 0's znd_step()
// snapshots work under zno_port_lock(), releases it, takes the port (lwIP)
// lock through the hooks for the N74/N75 calls, releases it, and revalidates
// and publishes results under zno_port_lock() again. The two locks never
// nest. The N74/N75 signal callbacks may only record flags (they run under
// the lwIP lock in responder callbacks and timers).
//
// Memory (host measurement; measure on the badge before any image enables
// ZNET_WITH_DISCOVERY): one ZND_EVENTS_MAX event slot is ~310 bytes, two
// owner queues are ~20 KiB, two browse mirrors are ~4.4 KiB, the N74 table
// and the N75 table are owned here (~6 KiB with both browse slots), and the
// root tabs add ~2.3 KiB. Event batching uses a staged table per owner slot
// in static storage (~18 KiB for two slots) instead of a ~9.5 KiB stack
// frame, so znd_append_events_stage() adds no large core-0 stack use; a
// result tuple build adds no retained storage.
//
// Nothing in this file is linked into either image while ZNET_WITH_DISCOVERY
// is off.

#ifndef ZENIBA_ZNET_DISCOVERY_H
#define ZENIBA_ZNET_DISCOVERY_H

#include <stdbool.h>
#include <stdint.h>

#include "py/obj.h"

#include "net_abi.h"
#include "tcp_listen.h"

// Active advertisements in the table: the N74 table holds one service.
#define ZND_ADVERT_MAX 1u
// Active browses. Equal to the N75 ZN_MDNS_BROWSE_MAX and the pin's
// MDNS_MAX_REQUESTS default of 2; a later stack that enables browsing must
// raise MDNS_MAX_REQUESTS.
#define ZND_BROWSE_MAX 2u
// Entries per browse. Equal to the N75 ZN_MDNS_BROWSE_ENTRIES.
#define ZND_ENTRIES_MAX 8u
// Events retained per owner slot waiting for znet.events().
#define ZND_EVENTS_MAX 32u
// Longest instance and host label stored (DNS label limit; the N74 name
// limit is 60 and its rename suffix takes at most 3 more bytes).
#define ZND_STORED_NAME_MAX 63u
// Longest service type, with its underscore (N74).
#define ZND_TYPE_MAX 15u
// TXT bounds, equal to N74/N75.
#define ZND_TXT_ITEMS 4u
#define ZND_TXT_BYTES 128u
#define ZND_TXT_ITEM_MAX 63u
#define ZND_TXT_KEY_MAX 9u

// Event kinds exposed on the znet module. 0 to 4 are the modznet and HTTP
// server kinds (modznet.h, znet_http_server.h); 5 to 7 are reserved by N72.
#define ZND_EVENT_ADVERTISED 8
#define ZND_EVENT_RENAMED 9
#define ZND_EVENT_ADVERTISE_FAILED 10
#define ZND_EVENT_WITHDRAWN 11
#define ZND_EVENT_BROWSE_ADDED 12
#define ZND_EVENT_BROWSE_CHANGED 13
#define ZND_EVENT_BROWSE_REMOVED 14
#define ZND_EVENT_BROWSE_OVERFLOW 15
#define ZND_EVENT_BROWSE_INVALIDATED 16

typedef struct {
    // The port (lwIP) lock. Every mDNS call runs with it held.
    void (*lock)(void *ctx);
    void (*unlock)(void *ctx);
    // Current VM epoch, nonzero.
    uint32_t (*vm_epoch)(void *ctx);
    // Current interface epoch, 0 when no interface or address is up.
    uint32_t (*interface_epoch)(void *ctx);
    // Current netif index, 0 when no interface or address is up.
    uint8_t (*netif_index)(void *ctx);
    // N54 listener record of an HTTP server transport listener token.
    bool (*listener_info)(void *ctx, uint32_t listener, zn_tcp_listen_info_t *out);
    // True while the calling thread runs on core 0.
    bool (*on_core0)(void *ctx);
} znd_port_t;

typedef struct {
    uint32_t advertised;      // advertisements accepted by N74
    uint32_t withdrawn;       // advertisements withdrawn (explicit or not)
    uint32_t renames;         // collision renames reported
    uint32_t failed;          // advertisement failures (collisions or service)
    uint32_t browses;         // browses started
    uint32_t cancelled;       // browses cancelled by close or finaliser
    uint32_t invalidated;     // browses invalidated on core 0
    uint32_t entries_added;   // result events of new entries
    uint32_t entries_changed; // result events of changed entries
    uint32_t entries_removed; // removal events of tracked entries
    uint32_t untracked;       // entries left untracked because the queue was full
    uint32_t data_dropped;    // data events dropped because the queue was full
    uint32_t requeued;        // events requeued after a failed batch build
    uint32_t late;            // signals for nothing this binding tracks
} znd_stats_t;

// Binds the port hooks and initialises the N74 and N75 tables. default_host
// is the mDNS host name the port gave the responder (the name used when this
// module has to add the netif). False without a valid port or host name, or
// after unbinding. NULL unbinds.
bool znd_bind(const znd_port_t *port, void *ctx, const char *default_host);

// Core 0 step: drains queued mDNS work, notices interface and timeline
// changes, mirrors N74/N75 state and queues events. No-op off core 0 and
// while unbound.
void znd_step(void);
// True when a step has work (a queued operation, a recorded signal or a
// pending wake).
bool znd_step_pending(void);
znd_stats_t znd_stats(void);

// Owner and VM lifecycle. See the caller duties above.
void znd_owner_stopped(uint8_t slot, uint32_t generation);
void znd_reset(void);
void znd_shutdown(void);
void znd_link_published(const zn_link_snapshot_t *snapshot);

// Appends up to `max` discovery events of the owner to the znet.events()
// list and returns that list. Call it even with `max == 0`: it re-signals
// the owner watch when events remain queued. Declared in modznet.c's build
// path under ZNET_WITH_DISCOVERY. When other event sources share the batch,
// modznet.c uses stage, then commit after every append succeeds, or rollback
// when any append raises, so no source loses its popped events.
mp_obj_t znd_append_events(uint8_t slot, uint32_t generation, mp_obj_t list, uint32_t max);
void znd_append_events_stage(uint8_t slot, uint32_t generation, mp_obj_t list, uint32_t max);
void znd_append_events_commit(uint8_t slot, uint32_t generation);
void znd_append_events_rollback(uint8_t slot, uint32_t generation);

// Server hooks, called by znet_http_server.c. The *_locked hook is called
// with zno_port_lock() held and only marks the withdrawal; znd_step()
// performs the mDNS call. The method objects sit in the Server locals table.
void znd_server_closed_locked(uint8_t server_slot, uint32_t server_generation);
mp_obj_t znd_server_advertisement(uint8_t server_slot, uint32_t server_generation);
extern const mp_obj_fun_builtin_var_t znd_server_advertise_obj;
extern const mp_obj_fun_builtin_fixed_t znd_server_withdraw_obj;

#ifdef ZND_TEST
// Test-only fault injection: makes the next znd_append_events() batch raise
// MemoryError while building record number `count` (0-based). 0xffffffff
// clears the fault.
void znd_test_fail_append_after(uint32_t count);
#endif

extern const mp_obj_fun_builtin_fixed_t znd_browse_obj;

// Entries for the znet module table (modznet.c, with ZNET_WITH_DISCOVERY).
#define ZNET_DISCOVERY_ENTRIES \
    { MP_ROM_QSTR(MP_QSTR_browse), MP_ROM_PTR(&znd_browse_obj) }, \
    { MP_ROM_QSTR(MP_QSTR_ADVERTISED), MP_ROM_INT(ZND_EVENT_ADVERTISED) }, \
    { MP_ROM_QSTR(MP_QSTR_RENAMED), MP_ROM_INT(ZND_EVENT_RENAMED) }, \
    { MP_ROM_QSTR(MP_QSTR_ADVERTISE_FAILED), MP_ROM_INT(ZND_EVENT_ADVERTISE_FAILED) }, \
    { MP_ROM_QSTR(MP_QSTR_WITHDRAWN), MP_ROM_INT(ZND_EVENT_WITHDRAWN) }, \
    { MP_ROM_QSTR(MP_QSTR_BROWSE_ADDED), MP_ROM_INT(ZND_EVENT_BROWSE_ADDED) }, \
    { MP_ROM_QSTR(MP_QSTR_BROWSE_CHANGED), MP_ROM_INT(ZND_EVENT_BROWSE_CHANGED) }, \
    { MP_ROM_QSTR(MP_QSTR_BROWSE_REMOVED), MP_ROM_INT(ZND_EVENT_BROWSE_REMOVED) }, \
    { MP_ROM_QSTR(MP_QSTR_BROWSE_OVERFLOW), MP_ROM_INT(ZND_EVENT_BROWSE_OVERFLOW) }, \
    { MP_ROM_QSTR(MP_QSTR_BROWSE_INVALIDATED), MP_ROM_INT(ZND_EVENT_BROWSE_INVALIDATED) },

#endif // ZENIBA_ZNET_DISCOVERY_H
