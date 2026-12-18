// SPDX-License-Identifier: Apache-2.0
//
// Raw lwIP TCP stream receive (plan row N31). Internal to firmware/net: no
// guest code and no Rust code includes it, and nothing here is part of the
// ABI in net_abi.h.
//
// One fixed entry per resource index (the queue's index space, N11). An
// entry owns one established PCB from zn_tcp_rx_adopt until it is released:
//
//   zn_tcp_rx_adopt()      reads the N30 result (peer_fin), takes the PCB
//                          from the connect table and installs the stream's
//                          arg, recv, err, sent and poll handlers in one call so no
//                          lwIP callback can run between take and install.
//                          Data lwIP held as refused before take is
//                          offered again at once.
//   recv callback          keeps the offered chain or refuses it whole.
//   zn_tcp_rx_read()       copies queued bytes out, then returns receive
//                          credit (tcp_recved) for exactly those bytes.
//   zn_tcp_rx_interface()  ends every entry of an older interface epoch.
//   zn_tcp_rx_reset()      ends and frees every entry of an older VM epoch.
//   zn_tcp_rx_cancel()     ends one entry (owner abort).
//   zn_tcp_rx_release()    frees an entry, closing its PCB gracefully with
//                          an abort as the fallback.
//
// Retention. An entry keeps at most one pbuf chain, read from the front with
// pbuf_free_header. A chain offered to an empty entry is always kept, so a
// chain larger than stream_max is never refused for good: its size is
// bounded by the TCP window, because credit is returned only as bytes are
// read. A chain offered to an entry that already holds bytes is appended only
// if the entry stays within stream_max bytes and the table within
// pool_pbufs_max pbufs; otherwise recv returns ERR_MEM without consuming it
// and lwIP keeps it as refused data. After a read the entry offers that
// refused data again at once (tcp_process_refused_data, lwIP private API in
// the pinned tree), so progress does not wait for lwIP's 250 ms timer. The
// worst case held by one entry is max(stream_max, TCP_WND) bytes.
//
// Receive credit. Kept bytes are not acknowledged to the window until read:
// the peer can have at most TCP_WND bytes in flight or queued here. Ending
// or releasing an entry with unread bytes frees them without credit; lwIP's
// close then sends a reset, as a socket close with unread data does.
//
// EOF and errors. Queued bytes are always read before EOF or an error. A FIN
// (seen by N30 before take, by lwIP with refused data or by this module)
// makes a drained read return OK with zero bytes, repeatedly. An lwIP err
// callback (reset, abort, eviction) means the PCB is gone: queued bytes stay
// readable, then the read returns the error status. An entry ended by this
// module (cancel, interface, reset) drops its bytes and returns the status
// at once.
//
// Shared callback context with the transmit row (N32, tcp_tx.h). lwIP has
// one callback argument per PCB. This table is the stream's common context:
// the argument is a token (index and a table-wide counter), never a pointer,
// and adopt installs all five handlers (arg, recv, err, sent, poll). N32's
// zn_tcp_tx_t installs nothing. The owner of both registers forwarding hooks
// with zn_tcp_rx_hooks: the sent handler calls hooks.sent (zn_tcp_tx_sent
// for that index and PCB) and the poll handler, every ZN_TCP_RX_POLL_INTERVAL
// coarse ticks, calls hooks.poll (zn_tcp_tx_poll). Their ZN_TCP_TX_WAKE_*
// result is signalled for the index shifted left by
// ZN_TCP_RX_SIGNAL_TX_SHIFT. Writes use the PCB from zn_tcp_rx_pcb, which is
// NULL once the entry lost or ended its PCB, so tcp_tx sees CLOSED. A
// callback whose token or PCB is not the entry's is late and forwards
// nothing. zn_tcp_rx_resolve maps an argument to its index for any other
// code that receives it. Ending an entry detaches every handler before the
// PCB is aborted or closed. N33 (close, tcp_close.h) takes the PCB with
// zn_tcp_rx_detach and closes or aborts it itself.
//
// Locks. Every function runs on core 0 with the port (lwIP) lock held, the
// same context as the lwIP callbacks. signal is called from inside lwIP
// callbacks and from the functions above; it may only record the event
// (zn_step_port_signal of N15). One table per stack: init and adopt
// register the table the callbacks resolve tokens against.
#ifndef ZENIBA_NET_TCP_RX_H
#define ZENIBA_NET_TCP_RX_H

#include <stddef.h>
#include <stdint.h>

#include "lwip/pbuf.h"
#include "lwip/tcp.h"
#include "net_abi.h"
#include "tcp_connect.h"

#define ZN_TCP_RX_INDICES 32u

// Entry states.
#define ZN_TCP_RX_FREE  0
#define ZN_TCP_RX_OPEN  1 // owns a PCB
#define ZN_TCP_RX_LOST  2 // lwIP's err callback took the PCB
#define ZN_TCP_RX_ENDED 3 // this module aborted the PCB

// Why an entry ended. Same values as ZN_TCP_REASON_* of tcp_connect.h.
#define ZN_TCP_RX_REASON_NONE      ZN_TCP_REASON_NONE
#define ZN_TCP_RX_REASON_LWIP      ZN_TCP_REASON_LWIP
#define ZN_TCP_RX_REASON_INTERFACE ZN_TCP_REASON_INTERFACE
#define ZN_TCP_RX_REASON_RESET     ZN_TCP_REASON_RESET
#define ZN_TCP_RX_REASON_CANCELLED ZN_TCP_REASON_CANCELLED

// Signal flags.
#define ZN_TCP_RX_SIGNAL_READABLE 1u // a read stopped returning WOULD_BLOCK
#define ZN_TCP_RX_SIGNAL_LOST     2u // lwIP took the PCB (err callback)
// A hook's ZN_TCP_TX_WAKE_* flags are signalled shifted by this much.
#define ZN_TCP_RX_SIGNAL_TX_SHIFT 2u

// lwIP coarse timer ticks (500 ms) between poll callbacks.
#define ZN_TCP_RX_POLL_INTERVAL 2u

// Forwarding hooks for the transmit side; each may be NULL. They return
// wake flags and must only record state (no lwIP calls that free the PCB).
typedef struct {
    uint32_t (*sent)(void *ctx, uint16_t index, struct tcp_pcb *pcb, uint16_t len);
    uint32_t (*poll)(void *ctx, uint16_t index, struct tcp_pcb *pcb);
    void *ctx;
} zn_tcp_rx_hooks_t;

typedef struct {
    uint8_t state;      // ZN_TCP_RX_*
    uint8_t reason;     // ZN_TCP_RX_REASON_*
    int8_t lwip_err;    // the lwIP code of the err callback, else ERR_OK
    uint8_t fin;        // the peer closed its side
    zn_status_t status; // OK while open, else what a drained read returns
    uint32_t queued;    // bytes kept and not yet read
} zn_tcp_rx_info_t;

// One entry. Private to tcp_rx.c; tests may read it.
typedef struct {
    zn_identity_t identity;
    struct tcp_pcb *pcb; // owned while OPEN, else NULL
    uint32_t token;      // lwIP callback argument; 0 unless OPEN
    struct pbuf *chain;  // kept bytes, front first; NULL when empty
    uint16_t pbufs;      // pbuf_clen(chain)
    zn_tcp_rx_info_t info;
} zn_tcp_rx_entry_t;

typedef struct {
    // Records an event for an index; generation is the identity sequence.
    void (*signal)(void *ctx, uint16_t index, uint32_t generation, uint32_t flags);
    void *ctx;
    zn_tcp_rx_hooks_t hooks;
    uint32_t stream_max;    // bytes an entry may hold before refusing a second chain
    uint32_t pool_pbufs_max; // pbufs the table may hold before refusing a second chain
    uint32_t counter;        // token counter, 24 bits
    uint32_t pool_pbufs, pool_bytes;       // held now by all entries
    uint32_t peak_pbufs, peak_bytes;       // highest seen
    uint32_t adopted, kept, refused, late; // counts
    zn_tcp_rx_entry_t entries[ZN_TCP_RX_INDICES];
} zn_tcp_rx_t;

// INVALID without signal, or for stream_max outside 1 to 0xffff or
// pool_pbufs_max 0.
zn_status_t zn_tcp_rx_init(zn_tcp_rx_t *rx,
                           void (*signal)(void *, uint16_t, uint32_t, uint32_t), void *ctx,
                           uint32_t stream_max, uint32_t pool_pbufs_max);

// Sets the transmit hooks (NULL clears them). Applies to every entry.
void zn_tcp_rx_hooks(zn_tcp_rx_t *rx, const zn_tcp_rx_hooks_t *hooks);

// Takes the connected PCB for id from the connect table and owns it. The
// connect result's peer_fin is read before take. BUSY when this index holds
// an entry (the connect entry is left alone); otherwise the statuses of
// zn_tcp_connect_take (STALE, WOULD_BLOCK, CLOSED). Data and a FIN lwIP held
// for the taker are offered at once, which may signal READABLE.
zn_status_t zn_tcp_rx_adopt(zn_tcp_rx_t *rx, zn_tcp_connect_t *connect, const zn_identity_t *id);

// Owns an established PCB a listener accepted (N54, tcp_listen.h) like
// adopt does a connected one: installs every stream handler in the same
// call, then offers the data and FIN lwIP held as refused at once. peer_fin
// is a FIN the listener saw with nothing refused. INVALID for a bad identity
// or a NULL pcb, BUSY when this index holds an entry; on any error the PCB
// is not touched and stays the caller's.
zn_status_t zn_tcp_rx_adopt_pcb(zn_tcp_rx_t *rx, const zn_identity_t *id, struct tcp_pcb *pcb,
                                int peer_fin);

// Copies up to len queued bytes into buf and returns credit for them.
// OK with *n > 0: bytes. OK with *n == 0: EOF (or len 0). WOULD_BLOCK:
// nothing yet. Once drained, a lost or ended entry returns its status
// (CLOSED, IO, CANCELLED). STALE for another identity, INVALID for a NULL
// buffer with len > 0 or a NULL n.
zn_status_t zn_tcp_rx_read(zn_tcp_rx_t *rx, const zn_identity_t *id, uint8_t *buf, size_t len,
                           size_t *n);

// STALE when the identity does not name the entry.
zn_status_t zn_tcp_rx_info(const zn_tcp_rx_t *rx, const zn_identity_t *id,
                           zn_tcp_rx_info_t *out);

// The PCB of an OPEN entry, for N32; NULL otherwise.
struct tcp_pcb *zn_tcp_rx_pcb(const zn_tcp_rx_t *rx, const zn_identity_t *id);

// The index an lwIP callback argument names if pcb is
// still that entry's PCB, else -1 (a late callback).
int zn_tcp_rx_resolve(void *arg, const struct tcp_pcb *pcb);

// Ends every OPEN entry not from interface_epoch (CANCELLED, reason
// INTERFACE) and drops its bytes. Returns how many.
uint32_t zn_tcp_rx_interface(zn_tcp_rx_t *rx, uint32_t interface_epoch);

// Ends and frees every entry not from vm_epoch (CANCELLED, reason RESET).
// Returns how many were OPEN.
uint32_t zn_tcp_rx_reset(zn_tcp_rx_t *rx, uint32_t vm_epoch);

// Ends an OPEN entry (CANCELLED, reason CANCELLED) and drops its bytes.
// STALE for another identity, CLOSED when it already ended.
zn_status_t zn_tcp_rx_cancel(zn_tcp_rx_t *rx, const zn_identity_t *id);

// Frees an entry and its bytes. An OPEN one detaches every handler and
// closes, falling back to abort if lwIP refuses the close. STALE for another
// identity.
zn_status_t zn_tcp_rx_release(zn_tcp_rx_t *rx, const zn_identity_t *id);

// Frees an entry and its bytes like release, but hands the PCB of an OPEN
// entry to the caller (N33) with every handler cleared instead of closing
// it; *out is NULL for a lost or ended entry. Unread bytes are dropped
// without credit. STALE for another identity, INVALID for a NULL out.
zn_status_t zn_tcp_rx_detach(zn_tcp_rx_t *rx, const zn_identity_t *id, struct tcp_pcb **out);

#endif // ZENIBA_NET_TCP_RX_H
