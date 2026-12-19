// SPDX-License-Identifier: Apache-2.0
//
// The native legacy network facade (task N41): what a worker sees as
// `zeniba_net` in its module cache, with the V1 methods, properties and
// results of experiment/refapps/zeniba_netapi.py and the V1 Transfer of
// experiment/network-service/zeniba_net.py.
//
//   facade.open(url, deadline_ms=60000, idle_ms=15000, *, callback=None)
//   facade.transfer(tid), end_id(arg), end_code(arg), ticks_ms(),
//   ticks_diff(a, b), and the constants EV_NET, EV_READABLE, EV_END, OK.
//
//   Transfer: readinto(buf), close(), result(), header(name), available()
//   and the properties id, owner, op, host, port, path, check_clock,
//   deadline_ms, idle_ms, created, phase, code, detail, status, length,
//   received, delivered, closed, ended.
//
// This file binds no module and installs nothing. The install belongs to
// N44 (zeniba_net_handover.c): it puts znlg_facade() into the worker's
// module cache as "zeniba_net" and posts EV_NET.
//
// Two notification paths, chosen by the caller of open():
//
//  - Default: direct events. The service posts EV_READABLE and EV_END to the
//    owner with znlg_notify(op = 0), which calls znlg_port_post() and never
//    touches the operation table. A worker with all eight operation entries
//    in use (ZO_PER_SLOT) can still open both of its transfers.
//  - callback=fn: one ZO_KIND_NATIVE operation entry of the owner, opened
//    and rooted before the transfer exists, as _zeniba.listen() does, and
//    given back if the open fails. The service completes it with
//    znlg_notify(op != 0), which is zo_signal(); the runtime then calls
//    fn(ctx, handle) after each completion. Transfer.op is the handle. A full
//    table raises NetError("no free operation handle: ...") and creates
//    nothing. close() cancels the entry. It is never FULL: the runtime merges
//    completions and retries its own post.
//
// Service (the core 0 side, N45 and the host bridge of the tests): the
// facade makes every decision about Python objects and none about the
// network. URL grammar, option ranges, limits, transfer IDs, the end codes
// and the state machine belong to firmware/src/net/http/legacy.rs and
// transfer.rs behind the znlg_service_t table. Every call may run on either
// core's dispatcher; the service guards its own state with a short lock and
// holds none of it while it calls back into this file.
//
// Caller duties:
//  - znlg_bind() once at boot, before any instance runs. NULL unbinds; open()
//    then raises NetError("no network service").
//  - znlg_owner_stopped() for every Stop of an instance, from the runtime's
//    teardown beside zo_stop_slot(), whether or not the instance has events
//    queued. It ends the instance's transfers silently (code 15) at once. A
//    stopped owner never depends on a failed post to be noticed.
//  - znlg_shutdown() before a soft reset, where zo_shutdown() runs. It ends
//    every transfer silently (code 16).
//  - The core 0 poll posts through znlg_notify() only.
//  - znlg_reset() when the VM starts clears the counters.
//
// Differences from V1, each deliberate:
//  - Transfer.header() and the other service-held fields answer None, 0 or
//    the cached final result once the service has forgotten the transfer.
//    V1 kept them in the Python object. The forgetting happens only after the
//    owner closed or stopped, or after a stale EV_END.
//  - There is no `headers` dict and no `progress`; header(name) is the guest
//    contract.
//  - system code (no bound instance) can use readinto, close and the
//    properties, as in V1, but open() raises ValueError("system code must
//    name an owner"), and the native facade accepts no `owner` argument.

#ifndef ZENIBA_NET_LEGACY_H
#define ZENIBA_NET_LEGACY_H

#include <stdbool.h>
#include <stdint.h>

// The V1 numbers. docs/author-guide.md "The network workers".
#define ZNLG_EV_NET 0x4E10
#define ZNLG_EV_READABLE 0x4E01
#define ZNLG_EV_END 0x4E02
#define ZNLG_OK 0

// Transfer records the service holds, for the whole badge. V1 MAX_TRANSFERS.
#define ZNLG_TRANSFERS 2u
// Buffer of the facade's transfers. V1 BUFFER of zeniba_netapi.py.
// find(): any owner.
#define ZNLG_ANY_OWNER 0xFFu
// Final states a service keeps for transfers it forgot.
#define ZNLG_TOMBSTONES 8u
#define ZNLG_BUFFER 1024
#define ZNLG_DEADLINE_MS 60000
#define ZNLG_IDLE_MS 15000
// A header value as V1 keeps it, and the host of a URL.
#define ZNLG_HEADER_MAX 128u
#define ZNLG_HOST_MAX 249u
#define ZNLG_PATH_MAX 256u

// Service results. Zero or positive is success.
#define ZNLG_E_ARGUMENT (-1) // a bad argument, see znlg_open_result_t.message
#define ZNLG_E_FULL (-2)     // no free transfer handle
#define ZNLG_E_MEMORY (-3)   // no memory for the transfer
#define ZNLG_E_STALE (-4)    // the service no longer holds it
#define ZNLG_E_CLOSED (-5)   // the owner closed it

// A transfer in the service: the record index and the number that tells a
// reused index apart. Ids repeat after 65535 opens; the sequence does not.
typedef struct {
    uint8_t index;
    uint32_t sequence;
} znlg_ref_t;

typedef struct {
    uint8_t slot;
    uint32_t generation;
    const char *url;
    uint32_t url_len;
    int32_t buffer;      // bytes
    int32_t deadline_ms; // saturated to the i32 range, as legacy.rs expects
    int32_t idle_ms;
    uint32_t op;         // operation handle of the callback path, 0 for events
    bool check_clock;
} znlg_open_t;

// The live state of a transfer.
typedef struct {
    uint8_t phase; // 0 NEW .. 8 END
    bool ended;
    bool closed;
    int16_t code; // -1 until ended
    uint64_t detail;
    uint16_t status;
    int32_t length; // Content-Length, -1 when chunked or before the head
    uint32_t available;
    uint64_t received;
    uint64_t delivered;
} znlg_live_t;

// Everything that does not change after open(), and the live state.
typedef struct {
    znlg_ref_t ref;
    uint16_t id;
    uint8_t slot;
    uint32_t generation;
    uint32_t op;
    uint32_t created; // ticks_ms at open
    int32_t deadline_ms;
    int32_t idle_ms;
    bool check_clock;
    uint16_t port;
    uint16_t host_len;
    uint16_t path_len;
    char host[ZNLG_HOST_MAX + 1u];
    char path[ZNLG_PATH_MAX + 1u];
    znlg_live_t live;
} znlg_info_t;

typedef struct {
    znlg_info_t info;
    // On ZNLG_E_ARGUMENT, the text of V1's ValueError (a static string).
    const char *message;
} znlg_open_result_t;

typedef struct {
    // Checks the arguments only, in V1's order, and reserves nothing.
    // ZNLG_OK or ZNLG_E_ARGUMENT with a message.
    int (*validate)(void *ctx, const znlg_open_t *args, const char **message);
    // Creates the transfer. ZNLG_OK, ZNLG_E_ARGUMENT, ZNLG_E_FULL for the
    // total and per-owner limits, or ZNLG_E_MEMORY. Nothing is created
    // otherwise.
    int (*open)(void *ctx, const znlg_open_t *args, znlg_open_result_t *out);
    // The open transfer with this id of the owner, or of any owner when slot is
    // ZNLG_ANY_OWNER (system code, as in V1). ZNLG_E_STALE for none, also for
    // one that was closed.
    int (*find)(void *ctx, uint8_t slot, uint32_t generation, uint16_t id, znlg_info_t *out);
    // The live state only. A transfer the service has forgotten answers with
    // its final state (ended, code, detail, status, counts, nothing available)
    // for as long as the service keeps it, at least for the last
    // ZNLG_TOMBSTONES ended transfers. ZNLG_E_STALE after that; the facade
    // then reports what it can know: 14, 15 or 16.
    int (*live)(void *ctx, const znlg_ref_t *ref, znlg_live_t *out);
    // Body bytes into buf. The count; ZNLG_E_CLOSED after close; ZNLG_E_STALE
    // when forgotten.
    int32_t (*read)(void *ctx, const znlg_ref_t *ref, uint8_t *buf, uint32_t len);
    // Idempotent. Never raises, never blocks. No event follows.
    int (*close)(void *ctx, const znlg_ref_t *ref);
    // A remembered header, name in lower case. The length written (at most
    // cap), ZNLG_E_STALE if the transfer is gone, or -1 for no such header.
    int32_t (*header)(void *ctx, const znlg_ref_t *ref, const uint8_t *name, uint32_t name_len, uint8_t *out,
        uint32_t cap);
    // The owner stopped: end its transfers with code 15, silently, and free
    // their records. Also the ones with nothing to post.
    void (*owner_stopped)(void *ctx, uint8_t slot, uint32_t generation);
    // End every transfer with code 16, silently.
    void (*shutdown)(void *ctx);
} znlg_service_t;

// What a notification returned. Same meaning as Post in transfer.rs.
#define ZNLG_POST_OK 0
#define ZNLG_POST_FULL 1
#define ZNLG_POST_STALE 2

// Port function: posts a supervisor event to the instance. On the badge it
// is zeniba_sv_post_event(); FULL is a full queue, STALE a stopping or
// replaced instance. Core 0 only.
int znlg_port_post(uint8_t slot, uint32_t generation, uint16_t kind, uint32_t arg);

// Installs the service. NULL unbinds.
void znlg_bind(const znlg_service_t *service, void *ctx);

// Core 0 notification of one transfer's owner. op == 0: a direct event, no
// operation entry. Otherwise zo_signal(op): OK, or STALE if the owner closed
// the handle or stopped.
int znlg_notify(uint8_t slot, uint32_t generation, uint32_t op, uint16_t kind, uint32_t arg);

// The instance stopped, see the caller duties above.
void znlg_owner_stopped(uint8_t slot, uint32_t generation);
void znlg_shutdown(void);
// Clears the counters. The object cache is a MicroPython root pointer and
// starts empty with each VM.
void znlg_reset(void);

// The facade object for the worker's module cache. Include py/obj.h first.
#ifdef MP_OBJ_NULL
mp_obj_t znlg_facade(void);
// V1's NetError. zeniba_wifi uses it too when built with
// ZWN_NETERROR_FROM_LEGACY.
extern const mp_obj_type_t znlg_type_NetError;
#endif

typedef struct {
    uint32_t opened;
    uint32_t refused;      // open() refused for the limits
    uint32_t op_refused;   // callback path without a free operation entry
    uint32_t op_released;  // entries given back because the open failed
    uint32_t rolled_back;  // transfers closed because building the object failed
    uint32_t notified;     // znlg_notify() calls
    uint32_t direct_posts; // of them through znlg_port_post()
    uint32_t signals;      // of them through zo_signal()
    uint32_t stale;        // notifications that found the owner gone
} znlg_stats_t;

znlg_stats_t znlg_stats(void);

#endif // ZENIBA_NET_LEGACY_H
