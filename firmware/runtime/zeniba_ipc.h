// SPDX-License-Identifier: Apache-2.0
//
// Service discovery and request/reply IPC between process instances (task
// S01). docs/ipc.md describes the guest API and the limits.
//
// A server instance registers one stable service name. A client looks the
// name up and sends a request. The request and its reply travel by value
// through a fixed table of records in static SRAM, so neither side ever holds
// an object of the other. Each record belongs to one client instance and one
// server instance, both named by (slot, generation), and to one registration
// of the service. A record ends exactly once: with the server's reply, a
// timeout, or the end of its server, and the client learns that ending
// through its own operation handle (zeniba_ops.h). The terminal status is
// stored in the record itself, so a client that cannot take events for a
// while, such as a paused foreground, loses nothing and holds no more than
// ZI_PER_CLIENT records.
//
// This file does not depend on MicroPython. zeniba_ipc_py.c is the guest
// binding and encodes values. The port supplies the lock, operation
// signalling and instance liveness: zeniba_runtime.c on the badge,
// tests/host_ipc.c and tests/unix/zipc on the host.

#ifndef ZENIBA_IPC_H
#define ZENIBA_IPC_H

#include <stdbool.h>
#include <stdint.h>

#define ZI_SLOTS 2
// Records in flight across both slots. Each client may hold ZI_PER_CLIENT,
// so one slot can never take the records the other needs.
#define ZI_RECORDS 8
#define ZI_PER_CLIENT 4
// Requests waiting for a server that has not yet taken them.
#define ZI_QUEUE_DEPTH 4
// Largest encoded request or reply.
#define ZI_MSG_MAX 512
// Containers nested inside the outermost value, which counts as level 1.
#define ZI_NEST_MAX 8
#define ZI_NAME_MAX 16
#define ZI_TIMEOUT_DEFAULT_MS 2000
#define ZI_TIMEOUT_MAX_MS 60000

// Results and terminal statuses. Guests see the same numbers.
#define ZI_OK 0
#define ZI_MISSING (-1)   // no live registration under that name or token
#define ZI_BUSY (-2)      // the service queue is full, or the name is taken
#define ZI_LIMIT (-3)     // the client already has ZI_PER_CLIENT requests
#define ZI_TIMEOUT (-4)   // no reply before the deadline
#define ZI_PEER_GONE (-5) // the server stopped or unregistered first
#define ZI_STALE (-6)     // the request or registration has already ended
#define ZI_PENDING (-7)   // the request has not ended yet
#define ZI_ARGUMENT (-8)

typedef struct {
    uint32_t registered;
    uint32_t unregistered;
    uint32_t requests;      // committed requests
    uint32_t taken;         // requests handed to a server callback
    uint32_t replies;       // replies stored
    uint32_t results;       // endings handed to a client callback
    uint32_t timeouts;
    uint32_t peer_gone;
    uint32_t missing;
    uint32_t busy;
    uint32_t limit;
    uint32_t stale_replies; // replies to a request that had already ended
    uint32_t abandoned;     // records freed because their client went away
    uint32_t queue_max;     // deepest service queue seen
    uint32_t records_max;   // most records in use at once
    uint32_t bytes_max;     // longest encoded message
} zi_stats_t;

// Port functions. The lock guards the whole table; no table function calls
// a port function other than the lock while holding it.
uint32_t zi_port_lock(void);
void zi_port_unlock(uint32_t state);
// Completes an operation handle (zo_signal). Returns whether it was live.
bool zi_port_signal(uint32_t handle);
// Whether the operation handle is still live for that instance (zo_live).
bool zi_port_live(uint32_t handle, uint8_t slot, uint32_t generation);
// The 32-bit monotonic microsecond clock. Called with the table lock held,
// so it must not take a lock, allocate or block: a plain read of the
// hardware timer (time_us_32() on the badge).
uint32_t zi_port_now_us(void);
// Whether the instance still occupies its slot (the supervisor's occupant).
// Called from zi_poll() only, which runs on core 0.
bool zi_port_instance(uint8_t slot, uint32_t generation);

// Empties the table and starts the counters over. The runtime's init().
void zi_reset(void);
// Whether `name` is a valid service name: 1..ZI_NAME_MAX bytes of a-z, 0-9,
// '_', '-' and '.', starting with a letter.
bool zi_name_valid(const char *name, uint32_t len);
// Registers the instance under `name`. `handle` is the instance's
// ZO_KIND_IPC_SERVICE operation, signalled whenever a request waits. Writes
// the registration's token. ZI_BUSY if another live registration holds the
// name, ZI_ARGUMENT if the instance has already registered.
int zi_register(uint8_t slot, uint32_t generation, const char *name, uint32_t len, uint32_t handle,
    uint32_t *token);
// Removes the instance's registration. Every request it has not answered
// ends with ZI_PEER_GONE. Writes the service handle so the caller can close
// it. ZI_STALE if the instance holds none.
int zi_unregister(uint8_t slot, uint32_t generation, uint32_t *handle);
// The token of the live registration of `name`, or ZI_MISSING. A token names
// one registration: after the server stops and another registers the same
// name, the old token is ZI_MISSING.
int zi_lookup(const char *name, uint32_t len, uint32_t *token);
// zi_lookup() for a request by name: a ZI_MISSING counts as a refusal.
int zi_target(const char *name, uint32_t len, uint32_t *token);
// Reserves a record for a request from the client instance to the
// registration `token`. ZI_MISSING, ZI_LIMIT or ZI_BUSY. Writes the record.
int zi_reserve(uint8_t slot, uint32_t generation, uint32_t token, uint32_t *record);
// Gives a reserved record back, when opening the client's handle failed.
void zi_release(uint32_t record);
// Queues the reserved record with its encoded request and signals the
// server. `handle` is the client's ZO_KIND_IPC_REQUEST operation. ZI_MISSING
// if the registration ended since zi_reserve(); the record is then free.
int zi_commit(uint32_t record, uint32_t handle, const uint8_t *data, uint32_t len, uint32_t deadline_us);
// Deadlines: a request expires once the 32-bit monotonic microsecond clock
// reaches its deadline, compared as a signed difference (see expired() in
// zeniba_ipc.c). zi_take_request(), zi_reply() and zi_poll() each read the
// clock with the table lock held and decide in the same critical section, so
// time spent waiting for the lock never makes an expired request look live.
// A request expires at the same instant whichever runs first, and exactly
// one of them ends it with ZI_TIMEOUT.
//
// The server's delivery: takes the oldest queued request for the instance
// that has not expired, copies its encoded value into `data`
// (ZI_MSG_MAX bytes) and writes its request ID. Expired requests it passes
// end with ZI_TIMEOUT. Signals the service again if more wait. ZI_STALE if
// none waits.
int zi_take_request(uint8_t slot, uint32_t generation, uint32_t *rid, uint8_t *data, uint32_t *len);
// Stores the server's encoded reply and signals the client. ZI_TIMEOUT if the
// request has expired: it then ends with ZI_TIMEOUT and the reply is
// dropped. ZI_STALE if the request had already ended, has already been
// answered or belongs to another server.
int zi_reply(uint8_t slot, uint32_t generation, uint32_t rid, const uint8_t *data, uint32_t len);
// The client's delivery for its request handle: the terminal status, and
// for ZI_OK the encoded reply. Frees the record. ZI_PENDING if the request
// has not ended, ZI_STALE if no record belongs to the handle.
int zi_take_result(uint8_t slot, uint32_t generation, uint32_t handle, int *status, uint8_t *data,
    uint32_t *len);
// The client abandons its request. Returns whether a record was freed.
bool zi_cancel(uint8_t slot, uint32_t generation, uint32_t handle);
// Core 0, between callbacks: ends requests past their deadline with
// ZI_TIMEOUT, frees records whose client handle is gone, and removes
// registrations whose server handle or instance is gone.
void zi_poll(void);
// The slot's instance is stopping: frees the requests it sent, removes its
// registration and ends every request it has not answered with
// ZI_PEER_GONE. Runs before the slot's operations are cancelled. Returns
// the number of records it touched.
uint32_t zi_stop_slot(uint8_t slot);
// Records in use by the slot as client, or by any client if slot is 0xff.
uint32_t zi_count(uint8_t slot);
zi_stats_t zi_stats(void);
// Static SRAM the table occupies: records and registrations.
uint32_t zi_table_bytes(void);

#endif // ZENIBA_IPC_H
