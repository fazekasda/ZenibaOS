// SPDX-License-Identifier: Apache-2.0
//
// The command queue from guest calls to core 0 (task N11). Internal to the
// native network C code: no Rust record mirrors it and it is not part of the
// ABI in net_abi.h.
//
// Producers are guest calls on either core. One consumer, the core 0 service
// pass, takes what they publish.
//
// Identity. The queue keeps, per resource index, the one identity that is
// live there. The owner registers it with zn_queue_open after the N09 handle
// table assigned it and before the guest can see the handle, and calls
// zn_queue_close when the guest closes it. Every check of an identity against
// that record happens under the queue lock, in the same critical section that
// acts on it, so a close or command for an older identity at a reused index
// is refused as STALE and changes nothing. The queue lock is never held while
// the handle table is used, and the table never calls the queue while it
// holds its own serialization, so the two never nest.
//
// Commands. A command is submitted in three steps:
//
//   1. zn_queue_reserve validates the command, allocates storage for the
//      bytes outside the lock and then claims a descriptor under the lock.
//   2. The producer copies its bytes into the storage outside the lock
//      (zn_queue_copy). No guest buffer pointer is kept.
//   3. zn_queue_publish makes the command visible under the lock, or
//      zn_queue_abort gives the descriptor and storage back at once.
//
// zn_queue_submit does all three. Every failure gives back what it took.
//
// Order. Commands come out in reserve order, not publish order: a command
// reserved earlier but not yet published holds back every later one, even if
// those are already published. Reserve order is the order of the critical
// sections in zn_queue_reserve.
//
// Close and stop never need a free descriptor and never wait. A close of the
// live identity always succeeds, also when the ring is full and also when it
// is repeated. After it the queue refuses new commands for that identity and
// frees the ones already published. The consumer receives the close only once
// no descriptor holds the identity, so a reservation still copying on the
// other core cannot publish after the index was handed back. Until the
// consumer took the close, zn_queue_open of a new identity at that index
// returns BUSY: the index is not retired yet.
//
// The lock only guards descriptor states and the per-index records.
// Allocation, freeing and byte copies run outside it. On the device the lock
// is a short spin lock shared by both cores; the host tests use a mutex.
#ifndef ZENIBA_NET_QUEUE_H
#define ZENIBA_NET_QUEUE_H

#include <stddef.h>
#include <stdint.h>

#include "net_abi.h"

// Descriptors.
#define ZN_QUEUE_DEPTH 8u
// Resource indices the queue tracks; identity.index must be lower.
#define ZN_QUEUE_INDICES 32u
// Most bytes one command may carry, the 512-byte stream step of the design.
#define ZN_QUEUE_MAX_BYTES 512u

// Hooks the queue calls. alloc returns NULL on failure. alloc, release and
// the byte copy are never called with the lock held.
typedef struct {
    void (*lock)(void *ctx);
    void (*unlock)(void *ctx);
    void *(*alloc)(void *ctx, size_t size);
    void (*release)(void *ctx, void *ptr, size_t size);
    void *ctx;
} zn_queue_ops_t;

// A command as a producer describes it. kind is the caller's nonzero tag;
// the queue does not interpret it.
typedef struct {
    zn_identity_t identity;
    uint32_t operation; // nonzero
    uint32_t length;    // bytes that follow, 0 to ZN_QUEUE_MAX_BYTES
    uint8_t kind;       // nonzero
} zn_command_t;

// What a producer holds between reserve and publish or abort.
typedef struct {
    uint8_t *bytes; // reserved storage, NULL when length is 0
    uint32_t length;
    uint16_t slot;  // descriptor
    uint16_t live;  // 1 until published or aborted
} zn_queue_ticket_t;

typedef enum {
    ZN_QUEUE_ITEM_COMMAND = 1, // a published command; call zn_queue_done
    ZN_QUEUE_ITEM_CLOSE = 2,   // identity is retired; its index may be reopened
    ZN_QUEUE_ITEM_STOPPED = 3, // stop finished: nothing is left anywhere
} zn_queue_item_kind_t;

// What the consumer takes. For a command, bytes stays valid until
// zn_queue_done; the descriptor is already free.
typedef struct {
    zn_queue_item_kind_t kind;
    zn_command_t command;
    uint8_t *bytes;
} zn_queue_item_t;

typedef enum {
    ZN_QUEUE_FREE = 0,
    ZN_QUEUE_RESERVED = 1, // claimed, bytes being copied
    ZN_QUEUE_READY = 2,    // published
} zn_queue_state_t;

typedef struct {
    zn_command_t command;
    uint8_t *bytes;
    uint32_t order; // reserve order, compared by wrap-safe difference
    uint8_t state;  // zn_queue_state_t
} zn_queue_entry_t;

typedef enum {
    ZN_QUEUE_INDEX_EMPTY = 0,   // no identity; zn_queue_open may register one
    ZN_QUEUE_INDEX_OPEN = 1,    // identity is live
    ZN_QUEUE_INDEX_CLOSING = 2, // closed; waiting for the consumer
} zn_queue_index_state_t;

typedef struct {
    zn_identity_t identity;
    uint8_t state; // zn_queue_index_state_t
} zn_queue_index_t;

typedef struct {
    zn_queue_ops_t ops;
    zn_queue_entry_t ring[ZN_QUEUE_DEPTH];
    zn_queue_index_t indices[ZN_QUEUE_INDICES];
    uint32_t next_order;
    uint8_t stopping; // set by zn_queue_stop
    uint8_t stopped;  // STOPPED was handed to the consumer
} zn_queue_t;

// Returns ZN_STATUS_INVALID if a hook is missing. Also the reset after
// STOPPED, when no producer or consumer runs.
zn_status_t zn_queue_init(zn_queue_t *q, const zn_queue_ops_t *ops);

// Registers the live identity of an index. OK, also when that identity is
// already open. INVALID for a bad identity, BUSY while the index holds
// another identity, CLOSED after a stop.
zn_status_t zn_queue_open(zn_queue_t *q, const zn_identity_t *identity);

// Producer side. reserve returns OK, INVALID (bad command), STALE (the
// identity is not the one open at its index), CLOSED (the identity is closing
// or the queue is stopping) or NO_SPACE (allocation failed or every
// descriptor is in use). On failure the ticket is not live.
zn_status_t zn_queue_reserve(zn_queue_t *q, const zn_command_t *cmd, zn_queue_ticket_t *t);
// Copies length bytes from src into the reserved storage. Outside the lock.
void zn_queue_copy(const zn_queue_ticket_t *t, const void *src);
// OK, or CLOSED if the identity was closed or the queue stopped meanwhile;
// then the storage is already freed. INVALID for a ticket that is not live.
zn_status_t zn_queue_publish(zn_queue_t *q, zn_queue_ticket_t *t);
// Frees the descriptor and storage at once. Does nothing for a dead ticket.
void zn_queue_abort(zn_queue_t *q, zn_queue_ticket_t *t);
// reserve, copy and publish. src may be NULL only when length is 0.
zn_status_t zn_queue_submit(zn_queue_t *q, const zn_command_t *cmd, const void *src);

// Closes the live identity. OK when it is open or already closing, whatever
// else is queued; never waits. STALE for any other identity, which changes
// nothing. INVALID for a bad identity.
zn_status_t zn_queue_close(zn_queue_t *q, const zn_identity_t *identity);
// Refuses new commands and opens, closes every open identity and frees the
// published commands. Always works.
void zn_queue_stop(zn_queue_t *q);

// Consumer side, core 0 only. Hands out closes first, lowest index first,
// then commands in reserve order, then STOPPED once after a stop when
// nothing is left. WOULD_BLOCK if nothing is ready. Commands of closing
// identities and all commands after a stop are freed, not handed out.
zn_status_t zn_queue_take(zn_queue_t *q, zn_queue_item_t *item);
// Frees the bytes of a command item. Outside the lock.
void zn_queue_done(zn_queue_t *q, zn_queue_item_t *item);

// Descriptors in use, reserved or published. A measurement only: it may be
// stale as soon as it returns. Takes the lock.
unsigned zn_queue_used(zn_queue_t *q);

#endif // ZENIBA_NET_QUEUE_H
