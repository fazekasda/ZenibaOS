// SPDX-License-Identifier: Apache-2.0
//
// The command queue from guest calls to core 0 (task N11). Internal to the
// native network C code: no Rust record mirrors it and it is not part of the
// ABI in net_abi.h.
//
// Producers are guest calls on either core. One consumer, the core 0 service
// pass, takes what they publish. A command is submitted in three steps:
//
//   1. zn_queue_reserve validates the arguments, allocates storage for the
//      bytes outside the lock and then claims a descriptor under the lock.
//   2. The producer copies its bytes into the reserved storage outside the
//      lock (zn_queue_copy). No guest buffer pointer is kept.
//   3. zn_queue_publish makes the command visible under the lock, or
//      zn_queue_abort gives the reservation back.
//
// zn_queue_submit does all three. Every failure gives back what was taken:
// the descriptor, the storage and nothing else.
//
// Close and stop never need a free descriptor and never wait. A close is
// kept per resource index, apart from the ring, so a full ring cannot hold
// it back. After a close the queue refuses new commands for that index and
// drops the ones already queued. The consumer receives the close only once
// no descriptor refers to the identity any more, so a reservation still
// copying on the other core cannot publish after the index was handed back.
// Until the consumer took the close, a command or close for a different
// identity at the same index is refused with ZN_STATUS_BUSY: the old
// resource has not been retired, so its index must not be reused yet.
//
// The lock only guards descriptor states and indices. Allocation, freeing
// and byte copies run outside it. On the device the lock is a short spin
// lock shared by both cores; the host tests use a mutex.
#ifndef ZENIBA_NET_QUEUE_H
#define ZENIBA_NET_QUEUE_H

#include <stddef.h>
#include <stdint.h>

#include "net_abi.h"

// Descriptors in the ring. A power of two is not required.
#define ZN_QUEUE_DEPTH 8u
// Resource indices the queue tracks closes for; identity.index must be lower.
#define ZN_QUEUE_INDICES 32u
// Most bytes one command may carry, the 512-byte stream step of the design.
#define ZN_QUEUE_MAX_BYTES 512u

// Hooks the queue calls. lock and unlock must not nest with any other lock
// the caller holds (design, "Native call and callback boundaries"). alloc
// returns NULL on failure. None of them is called with the lock held,
// except lock and unlock themselves.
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
    uint8_t *bytes;     // reserved storage, NULL when length is 0
    uint32_t length;
    uint16_t slot;      // descriptor in the ring
    uint16_t live;      // 1 until published or aborted
} zn_queue_ticket_t;

typedef enum {
    ZN_QUEUE_ITEM_COMMAND = 1, // a published command; call zn_queue_done
    ZN_QUEUE_ITEM_CLOSE = 2,   // identity is retired here; nothing to free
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
    ZN_QUEUE_RESERVED = 1,  // claimed, bytes being copied
    ZN_QUEUE_READY = 2,     // published
} zn_queue_state_t;

typedef struct {
    zn_command_t command;
    uint8_t *bytes;
    uint8_t state; // zn_queue_state_t
} zn_queue_entry_t;

typedef struct {
    zn_identity_t identity;
    uint8_t pending; // 1 from zn_queue_close until the consumer takes it
} zn_queue_close_t;

typedef struct {
    zn_queue_ops_t ops;
    zn_queue_entry_t ring[ZN_QUEUE_DEPTH];
    zn_queue_close_t closes[ZN_QUEUE_INDICES];
    uint16_t head;    // oldest descriptor in use
    uint16_t count;   // descriptors in use, any state but FREE
    uint8_t stopping; // set by zn_queue_stop
    uint8_t stopped;  // STOPPED was handed to the consumer
} zn_queue_t;

// Returns ZN_STATUS_INVALID if a hook is missing.
zn_status_t zn_queue_init(zn_queue_t *q, const zn_queue_ops_t *ops);

// Producer side. reserve returns OK, INVALID (bad command), CLOSED (the
// identity is being closed or the queue is stopping), BUSY (the index still
// holds an unretired close of another identity) or NO_SPACE (allocation
// failed or the ring is full). On failure the ticket is not live.
zn_status_t zn_queue_reserve(zn_queue_t *q, const zn_command_t *cmd, zn_queue_ticket_t *t);
// Copies length bytes from src into the reserved storage. Outside the lock.
void zn_queue_copy(const zn_queue_ticket_t *t, const void *src);
// OK, or CLOSED if the identity was closed or the queue stopped meanwhile;
// then the storage is already freed. INVALID for a ticket that is not live.
zn_status_t zn_queue_publish(zn_queue_t *q, zn_queue_ticket_t *t);
void zn_queue_abort(zn_queue_t *q, zn_queue_ticket_t *t);
// reserve, copy and publish. src may be NULL only when length is 0.
zn_status_t zn_queue_submit(zn_queue_t *q, const zn_command_t *cmd, const void *src);

// Marks the identity closed. OK, also when it is already closed. INVALID for
// a bad identity, BUSY for a different identity at an unretired index.
zn_status_t zn_queue_close(zn_queue_t *q, const zn_identity_t *identity);
// Refuses new commands from now on and drops the queued ones. Always works.
void zn_queue_stop(zn_queue_t *q);

// Consumer side, core 0 only. Hands out closes first, lowest index first,
// then commands in publish order, then STOPPED once after a stop when
// nothing is left. WOULD_BLOCK if nothing is ready. Commands of closed
// identities and all commands after a stop are freed, not handed out.
zn_status_t zn_queue_take(zn_queue_t *q, zn_queue_item_t *item);
// Frees the bytes of a command item. Outside the lock.
void zn_queue_done(zn_queue_t *q, zn_queue_item_t *item);

#endif // ZENIBA_NET_QUEUE_H
