// SPDX-License-Identifier: Apache-2.0
//
// Raw lwIP TCP listener (plan row N54). Internal to firmware/net: no guest
// code and no Rust code includes it, and nothing here is part of the ABI in
// net_abi.h.
//
// One fixed entry per resource index (the queue's index space, N11). An
// entry owns one listening PCB and the established connections it accepted
// that the owner has not taken yet:
//
//   zn_tcp_listen_open()      binds the current interface address and a
//                             port, listens and installs the accept handler
//                             in one call.
//   accept callback           queues an established PCB with this module's
//                             own recv and err handlers.
//   zn_tcp_listen_accept()    hands the oldest queued PCB to the receive
//                             table (N31, zn_tcp_rx_adopt_pcb) under a new
//                             stream identity. From then on the stream is an
//                             ordinary N31 stream: N32 writes to it and N33
//                             closes it with the one close table.
//   zn_tcp_listen_interface() ends every listener of an older interface epoch.
//   zn_tcp_listen_reset()     ends and frees every listener of an older VM epoch.
//   zn_tcp_listen_close()     ends and frees one listener (owner close).
//
// Collisions. Open refuses a port that any listening PCB on the stack
// already serves on an overlapping address (the same address, or either one
// the any address), whoever owns it, with BUSY. lwIP's own bind check
// refuses a port that a connection without SO_REUSEADDR uses, also BUSY. A
// refused open allocates nothing and touches no other PCB, so listeners and
// streams already established keep working.
//
// Port reuse. The listening PCB sets SO_REUSEADDR, which its accepted
// connections inherit. After a listener closes, a new one can open the same
// port at once although streams accepted earlier are still established or
// in TIME_WAIT. The collision check above still refuses a second listener.
//
// Backlog. backlog is 1 to ZN_TCP_LISTEN_BACKLOG_MAX. lwIP counts half-open
// connections (SYN received) against it and ignores further SYNs once it is
// reached, so the peer retransmits. The accept callback marks each queued
// connection delayed (tcp_backlog_delayed), so half-open and queued
// connections together never exceed backlog. Taking one, losing one or
// aborting one gives its place back (tcp_backlog_accepted, also called by
// lwIP when it frees the PCB).
//
// Before accept. A queued connection's recv handler refuses data (ERR_MEM),
// so lwIP keeps it as refused data, and records a FIN that arrives with
// nothing refused. zn_tcp_listen_accept passes that FIN to N31, whose adopt
// offers the refused data again at once. lwIP drops a FIN segment that
// arrives behind refused data; the peer retransmits it after adoption.
// lwIP's err callback for a queued connection (reset by the peer, eviction)
// removes it from the queue without touching the PCB.
//
// Waiting. A connection that is still queued ZN_TCP_LISTEN_WAIT_MS after the
// accept callback is aborted (RST) and leaves the queue, which gives its
// backlog place and its PCB back. A queued connection's poll handler counts
// lwIP's slow timer for this. Adoption replaces that handler, so an accepted
// stream has no such limit.
//
// Ending a listener. The listening PCB loses its handlers and is closed
// (lwIP frees it at once). Half-open connections of that listener are
// aborted at once (RST) rather than left for lwIP's SYN timer, and queued
// connections lose their handlers and are aborted. Streams already accepted
// belong to N31 and are not affected. An entry ended by the interface epoch
// keeps its identity until the owner closes it, so accept returns CANCELLED;
// close and reset free it.
//
// PCB identity. Every lwIP callback argument is a token (a table-wide
// counter and a tag), never a pointer: the listener token's low byte is the
// index, a queued connection's is 0x80 | index << 2 | queue slot. A callback
// whose token or PCB does not match the live entry is late: a late accept
// aborts the PCB it was given, a late recv frees offered data, a late err is
// counted and ignored. Only zn_tcp_listen_accept passes a PCB on, and only
// to N31.
//
// Locks. Every function runs on core 0 with the port (lwIP) lock held, the
// same context as the lwIP callbacks, so accept moves a PCB from the queue to
// N31 and installs the stream handlers with no callback in between. signal
// is called from inside lwIP callbacks and from the functions above; it may
// only record the event (zn_step_port_signal of N15). One table per stack:
// init and open register the table the callbacks resolve tokens against.
#ifndef ZENIBA_NET_TCP_LISTEN_H
#define ZENIBA_NET_TCP_LISTEN_H

#include <stdint.h>

#include "lwip/tcp.h"
#include "net_abi.h"
#include "tcp_rx.h"

// Resource indices served, the same as the queue's (ZN_QUEUE_INDICES).
#define ZN_TCP_LISTEN_INDICES 32u
// Established connections one listener may hold, half-open ones included.
#define ZN_TCP_LISTEN_BACKLOG_MAX 4u
// Longest a connection waits to be accepted, to within half a second. It is
// longer than the 15 s after which a stalled or idle client loses its place, so
// a client behind such ones gets the first freed place.
#define ZN_TCP_LISTEN_WAIT_MS 20000u

// Entry states.
#define ZN_TCP_LISTEN_FREE  0
#define ZN_TCP_LISTEN_OPEN  1 // owns a listening PCB
#define ZN_TCP_LISTEN_ENDED 2 // ended by the interface epoch; owner must close

// Why an entry ended. Same values as ZN_TCP_REASON_* of tcp_connect.h.
#define ZN_TCP_LISTEN_REASON_NONE      ZN_TCP_REASON_NONE
#define ZN_TCP_LISTEN_REASON_INTERFACE ZN_TCP_REASON_INTERFACE
#define ZN_TCP_LISTEN_REASON_RESET     ZN_TCP_REASON_RESET

// Signal flags.
#define ZN_TCP_LISTEN_SIGNAL_ACCEPTABLE 1u // the queue stopped being empty
#define ZN_TCP_LISTEN_SIGNAL_ENDED      2u // the listener ended

// One queued connection. Private to tcp_listen.c; tests may read it.
typedef struct {
    struct tcp_pcb *pcb; // owned while queued, else NULL
    uint32_t token;      // lwIP callback argument; 0 when free
    uint8_t fin;         // the peer closed with nothing refused
    uint16_t since;      // tcp_ticks of the accept callback, low bits
} zn_tcp_listen_pending_t;

typedef struct {
    uint8_t state;      // ZN_TCP_LISTEN_*
    uint8_t reason;     // ZN_TCP_LISTEN_REASON_*
    uint8_t backlog;    // as opened
    uint8_t queued;     // connections waiting for accept
    uint16_t port;      // host order
    uint16_t reserved;
    uint32_t address;   // bound IPv4 address, network order
    zn_status_t status; // OK while open, else what accept returns
} zn_tcp_listen_info_t;

// One entry. Private to tcp_listen.c; tests may read it.
typedef struct {
    zn_identity_t identity;
    struct tcp_pcb *pcb; // the listening PCB while OPEN, else NULL
    uint32_t token;      // lwIP callback argument; 0 unless OPEN
    // Oldest first; slots 0 to info.queued - 1 are in use.
    zn_tcp_listen_pending_t queue[ZN_TCP_LISTEN_BACKLOG_MAX];
    zn_tcp_listen_info_t info;
} zn_tcp_listen_entry_t;

typedef struct {
    // Records an event for an index; generation is the identity sequence.
    void (*signal)(void *ctx, uint16_t index, uint32_t generation, uint32_t flags);
    void *ctx;
    uint32_t counter; // token counter, 24 bits
    // Counts.
    uint32_t opened, refused; // opens accepted, opens refused for a collision
    uint32_t queued, accepted; // connections queued by lwIP, taken by the owner
    uint32_t lost;     // queued connections lwIP's err callback took
    uint32_t aborted;  // queued and half-open connections this module aborted,
                       // expired ones included
    uint32_t overflow; // accept callbacks with the queue full
    uint32_t no_pcb;   // accept callbacks lwIP made without a PCB (ERR_MEM)
    uint32_t late;     // callbacks for an entry that no longer matches
    zn_tcp_listen_entry_t entries[ZN_TCP_LISTEN_INDICES];
} zn_tcp_listen_t;

// INVALID without signal.
zn_status_t zn_tcp_listen_init(zn_tcp_listen_t *t,
                               void (*signal)(void *, uint16_t, uint32_t, uint32_t), void *ctx);

// Listens on address (the current interface's IPv4 address, network order)
// and port. interface_epoch is the current one; an identity from another
// epoch is STALE. INVALID for a bad identity, address 0, port 0 or backlog
// outside 1 to ZN_TCP_LISTEN_BACKLOG_MAX; BUSY when the index holds an entry
// or the port collides (see Collisions); NO_SPACE when lwIP has no PCB. On
// any error nothing stays allocated.
zn_status_t zn_tcp_listen_open(zn_tcp_listen_t *t, const zn_identity_t *id,
                               uint32_t interface_epoch, uint32_t address, uint16_t port,
                               uint8_t backlog);

// Moves the oldest queued connection of the listener id names into rx under
// stream (a new identity of the same VM and interface epoch, for a free rx
// index). OK: the stream is now N31's. WOULD_BLOCK with nothing queued.
// STALE for another listener identity, or a stream identity of another
// epoch. INVALID or BUSY as zn_tcp_rx_adopt_pcb gives them, with the
// connection left queued. An ended listener returns its status.
zn_status_t zn_tcp_listen_accept(zn_tcp_listen_t *t, const zn_identity_t *id, zn_tcp_rx_t *rx,
                                 const zn_identity_t *stream);

// STALE when the identity does not name the entry.
zn_status_t zn_tcp_listen_info(const zn_tcp_listen_t *t, const zn_identity_t *id,
                               zn_tcp_listen_info_t *out);

// Ends every OPEN entry not from interface_epoch (CANCELLED, reason
// INTERFACE). Returns how many.
uint32_t zn_tcp_listen_interface(zn_tcp_listen_t *t, uint32_t interface_epoch);

// Ends and frees every entry not from vm_epoch. Returns how many were OPEN.
uint32_t zn_tcp_listen_reset(zn_tcp_listen_t *t, uint32_t vm_epoch);

// Ends and frees the entry. The index and the port are free at once. STALE
// for another identity; a repeated close is STALE and does nothing.
zn_status_t zn_tcp_listen_close(zn_tcp_listen_t *t, const zn_identity_t *id);

#endif // ZENIBA_NET_TCP_LISTEN_H
