// SPDX-License-Identifier: Apache-2.0
//
// Raw lwIP TCP client connect (plan row N30). Internal to firmware/net: no
// guest code and no Rust code includes it, and nothing here is part of the
// ABI in net_abi.h.
//
// One fixed table entry per resource index (the queue's index space, N11).
// An entry runs one connect from tcp_new to an established PCB or a final
// error:
//
//   zn_tcp_connect_start()     tcp_new and tcp_connect. An error lwIP gives
//                              at once comes back from this call and leaves
//                              the entry free. OK means in progress (the
//                              guest's EINPROGRESS).
//   connected / err callbacks  move the entry to CONNECTED or FAILED and
//                              signal the index once.
//   zn_tcp_connect_poll()      ends connects whose deadline passed.
//   zn_tcp_connect_interface() ends every entry of an older interface epoch.
//   zn_tcp_connect_reset()     ends every entry of an older VM epoch.
//   zn_tcp_connect_cancel()    ends one entry (owner close).
//   zn_tcp_connect_result()    reads the outcome for an identity.
//   zn_tcp_connect_take()      hands an established PCB to the stream rows
//                              (N31, N32) and frees the entry.
//   zn_tcp_connect_release()   frees a finished entry.
//
// PCB identity. The PCB pointer lives only in this table. The lwIP callback
// argument is a token (index and a table-wide counter), not a pointer, and a
// callback whose token does not match the live entry is a late callback: a
// late connected callback aborts the PCB it was given, a late err callback
// is ignored. Guest objects hold the zn_identity_t only. Only
// zn_tcp_connect_take returns a PCB, and only to core 0 native code.
//
// Ending a connect detaches every handler first (arg, connected, recv, err),
// then aborts, so lwIP calls nothing of ours afterwards and the entry never
// references the PCB again. lwIP's own err callback means the PCB is gone.
//
// Before take, received data is refused (recv returns ERR_MEM), so lwIP keeps
// it as refused data and offers it again to the taker's callbacks. A FIN
// that arrives with no refused data is recorded in the result instead.
//
// Locks. Every function runs on core 0 with the port (lwIP) lock held, the
// same context as the lwIP callbacks. signal is called from inside lwIP
// callbacks and from the functions above with that lock held; it may only
// record the event (zn_step_port_signal of N15). One table per stack: start
// registers the table the callbacks resolve tokens against.
//
// Time is wrapping u32 milliseconds compared by wrap-safe difference.
// Deadlines are 1 to 2^31 - 1 ms.
#ifndef ZENIBA_NET_TCP_CONNECT_H
#define ZENIBA_NET_TCP_CONNECT_H

#include <stdint.h>

#include "lwip/tcp.h"
#include "net_abi.h"

// Resource indices served, the same as the queue's (ZN_QUEUE_INDICES).
#define ZN_TCP_CONNECT_INDICES 32u
#define ZN_TCP_CONNECT_TIMEOUT_MAX 0x7fffffffu

// Entry states.
#define ZN_TCP_CONNECT_FREE       0
#define ZN_TCP_CONNECT_CONNECTING 1
#define ZN_TCP_CONNECT_CONNECTED  2
#define ZN_TCP_CONNECT_FAILED     3

// Why an entry ended without a connection. lwip_err in the result keeps the
// raw lwIP code, which the binding maps to errno as V1 modlwip does.
#define ZN_TCP_REASON_NONE      0
#define ZN_TCP_REASON_LWIP      1 // lwIP err callback (reset, abort, eviction)
#define ZN_TCP_REASON_TIMEOUT   2 // the connect deadline passed
#define ZN_TCP_REASON_INTERFACE 3 // the interface epoch moved on
#define ZN_TCP_REASON_RESET     4 // the VM epoch moved on
#define ZN_TCP_REASON_CANCELLED 5 // the owner cancelled

// Signal flags.
#define ZN_TCP_SIGNAL_DONE 1u // the entry left CONNECTING
#define ZN_TCP_SIGNAL_LOST 2u // a CONNECTED entry lost its PCB before take

typedef struct {
    uint8_t state;    // ZN_TCP_CONNECT_*
    uint8_t reason;   // ZN_TCP_REASON_*
    int8_t lwip_err;  // ERR_OK, or the lwIP code of the err callback
    uint8_t peer_fin; // the peer closed before take
    zn_status_t status; // OK while connecting or connected, else why it ended
} zn_tcp_connect_result_t;

// One entry. Private to tcp_connect.c; tests may read it.
typedef struct {
    zn_identity_t identity;
    struct tcp_pcb *pcb; // owned while CONNECTING or CONNECTED, else NULL
    uint32_t token;      // lwIP callback argument; 0 when free
    uint32_t started_ms;
    uint32_t timeout_ms;
    zn_tcp_connect_result_t result;
} zn_tcp_connect_entry_t;

typedef struct {
    // Records an event for an index; generation is the identity sequence.
    void (*signal)(void *ctx, uint16_t index, uint32_t generation, uint32_t flags);
    void *ctx;
    uint32_t counter; // token counter, 24 bits
    uint32_t started, connected, failed, cancelled, late; // counts
    zn_tcp_connect_entry_t entries[ZN_TCP_CONNECT_INDICES];
} zn_tcp_connect_t;

// INVALID without signal.
zn_status_t zn_tcp_connect_init(zn_tcp_connect_t *t,
                                void (*signal)(void *, uint16_t, uint32_t, uint32_t),
                                void *ctx);

// Starts a connect to an IPv4 address (network order) and port. interface_epoch
// is the current one; an identity from another epoch is STALE. INVALID for a
// bad identity, address 0, port 0 or a deadline out of range; BUSY when the
// index holds an entry; NO_SPACE when lwIP has no PCB or SYN buffer; IO when
// lwIP refuses the route or the netif. On any error nothing stays allocated.
zn_status_t zn_tcp_connect_start(zn_tcp_connect_t *t, const zn_identity_t *id,
                                 uint32_t interface_epoch, uint32_t address, uint16_t port,
                                 uint32_t now_ms, uint32_t timeout_ms);

// Ends connects whose deadline passed (IO, reason TIMEOUT). Returns how many.
uint32_t zn_tcp_connect_poll(zn_tcp_connect_t *t, uint32_t now_ms);

// Ends every live entry not from interface_epoch (CANCELLED, reason
// INTERFACE), connected or not. Returns how many.
uint32_t zn_tcp_connect_interface(zn_tcp_connect_t *t, uint32_t interface_epoch);

// Ends every live entry not from vm_epoch and frees every entry not from it
// (CANCELLED, reason RESET). Returns how many were live.
uint32_t zn_tcp_connect_reset(zn_tcp_connect_t *t, uint32_t vm_epoch);

// Ends a live entry (CANCELLED, reason CANCELLED). STALE when the identity
// does not match, CLOSED when it already ended.
zn_status_t zn_tcp_connect_cancel(zn_tcp_connect_t *t, const zn_identity_t *id);

// STALE when the identity does not name the entry.
zn_status_t zn_tcp_connect_result(const zn_tcp_connect_t *t, const zn_identity_t *id,
                                  zn_tcp_connect_result_t *out);

// CONNECTED only: detaches this module's handlers, gives the PCB to the
// caller and frees the entry. WOULD_BLOCK while connecting, CLOSED after
// failure, STALE for another identity.
zn_status_t zn_tcp_connect_take(zn_tcp_connect_t *t, const zn_identity_t *id,
                                struct tcp_pcb **out);

// Frees an entry. A live one is ended first, a connected one with a graceful
// close that falls back to abort. STALE for another identity.
zn_status_t zn_tcp_connect_release(zn_tcp_connect_t *t, const zn_identity_t *id);

#endif // ZENIBA_NET_TCP_CONNECT_H
