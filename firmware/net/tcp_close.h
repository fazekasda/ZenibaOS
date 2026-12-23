// SPDX-License-Identifier: Apache-2.0
//
// Raw lwIP TCP stream close (plan row N33). Internal to firmware/net: no
// guest code and no Rust code includes it, and nothing here is part of the
// ABI in net_abi.h.
//
// A stream lives in the receive table (N31, tcp_rx.h) from adopt until the
// owner closes it. Closing moves the PCB out of that table under the same
// port lock, so the guest identity is dead at once and no handler of the
// stream runs again:
//
//   zn_tcp_close_stream()    graceful close. zn_tcp_rx_detach frees the rx
//                            entry and hands over the PCB with every handler
//                            cleared, then tcp_close. When lwIP accepts the
//                            close the PCB is lwIP's and this module never
//                            references it again. When lwIP refuses, the
//                            PCB waits in a close slot and is retried.
//   zn_tcp_close_abort()     forced abort: the same handover, then
//                            tcp_abort (RST). For a deliberate abort by the
//                            owner or a stop.
//   zn_tcp_close_poll()      retries refused closes and aborts those whose
//                            deadline passed. Then it ends closed
//                            connections that lwIP kept too long (below).
//   zn_tcp_close_cut()       aborts every closed connection lwIP still has,
//                            for a stop that ends the polls.
//   zn_tcp_close_interface() aborts waiting closes of another interface epoch.
//   zn_tcp_close_reset()     aborts waiting closes of another VM epoch.
//
// What the peer sees. A graceful close sends a FIN after the bytes already
// queued by N32 writes: lwIP keeps sending them after tcp_close, so the
// N32 drained state does not gate the close. Bytes the reader had not read
// are dropped without credit, so lwIP's close sends a reset instead, as a
// socket close with unread data does (N31). A stream that lwIP already lost
// (err callback) or that N31 ended only has its rx entry freed. In the
// pinned lwIP 2.2.1 tcp_close of an established stream returns ERR_OK even
// when the FIN cannot be allocated (TF_CLOSEPEND, retried by lwIP's timer).
// The refused path stays for other errors and other pins.
//
// Close slots. A fixed pool, not indexed by resource index, so the owner's
// index is free for reuse at once. A slot holds the PCB with this module's
// own handlers: recv consumes and credits any data (and the FIN), err marks
// the PCB gone and frees the slot without touching it, sent and poll are
// not installed. The lwIP callback argument is a token (slot and a
// table-wide counter), never a pointer, and a callback whose token or PCB is
// not the slot's is late: it frees offered data and touches nothing else.
// Every retry clears all handlers before tcp_close and reinstalls them only
// if lwIP refuses again. When every slot is in use a refused close is
// aborted at once.
//
// The deadline of a closed connection. tcp_close leaves the PCB to lwIP,
// which keeps it while the peer has something to take or to say: unsent
// bytes, a FIN without an ACK, a FIN that does not come. A peer that is gone
// is retransmitted to for minutes, and one that answers with a closed window
// is kept for good, so a few of them take every PCB (K06). Each poll looks at
// lwIP's active PCBs for those that are closed (TF_RXCLOSED, so nobody reads
// them any more) and in FIN_WAIT_1, FIN_WAIT_2, CLOSING or LAST_ACK, or
// still wait to send their FIN. One is aborted (RST) when the peer
// acknowledged nothing new for ZN_TCP_CLOSE_STALL_MS, and in any case
// ZN_TCP_CLOSE_LINGER_MS after the poll saw it first. It does not matter who
// closed it: this module, N30's release, N31's release or MicroPython's
// socket. A connection whose send side alone was shut down still receives and
// is left alone. TIME_WAIT needs no deadline: it holds no pbuf, and
// tcp_alloc takes the oldest one back when the PCBs run out. An owner that
// keeps its own, shorter deadline on a closed PCB (the CTF's HTTP transport)
// acts first. No handler and no argument of the PCB is touched.
//
// Release counting. Each PCB is given back exactly once: by an accepted
// close, by tcp_abort, or by lwIP through the err callback. The counters
// below add up to every stream this module took.
//
// Locks. Every function runs on core 0 with the port (lwIP) lock held, the
// same context as the lwIP callbacks. One table per stack: init registers
// the table the callbacks resolve tokens against.
//
// Time is wrapping u32 milliseconds compared by wrap-safe difference.
// Deadlines are 1 to 2^31 - 1 ms.
#ifndef ZENIBA_NET_TCP_CLOSE_H
#define ZENIBA_NET_TCP_CLOSE_H

#include <stdint.h>

#include "lwip/tcp.h"
#include "net_abi.h"
#include "tcp_rx.h"

#define ZN_TCP_CLOSE_SLOTS 32u
#define ZN_TCP_CLOSE_TIMEOUT_MAX 0x7fffffffu
// A closed connection: the longest time without a new ACK, as the CTF's HTTP
// transport (ZNHL_CLOSE_MS) and lwIP's own FIN_WAIT_2 limit, and the longest
// time in all, lwIP's own LAST_ACK limit (2 MSL).
#define ZN_TCP_CLOSE_STALL_MS 20000u
#define ZN_TCP_CLOSE_LINGER_MS 120000u

// One waiting close. Private to tcp_close.c; tests may read it.
typedef struct {
    struct tcp_pcb *pcb; // owned while waiting, else NULL
    uint32_t token;      // lwIP callback argument; 0 when free
    uint32_t vm_epoch;
    uint32_t interface_epoch;
    uint32_t started_ms;
    uint32_t timeout_ms;
    uint32_t attempts; // tcp_close calls refused so far
} zn_tcp_close_slot_t;

// What the poll remembers of one closed connection. Private to tcp_close.c.
typedef struct {
    const struct tcp_pcb *pcb; // NULL when free; followed only while lwIP lists it
    uint16_t local_port, remote_port;
    uint32_t snd_lbb;     // with pcb and the ports, which connection this is
    uint32_t lastack;    // the highest byte the peer acknowledged
    uint32_t closed_ms;   // when a poll saw it first
    uint32_t progress_ms; // when lastack last moved
} zn_tcp_close_linger_t;

typedef struct {
    uint32_t counter; // token counter, 24 bits
    uint32_t waiting; // slots in use
    // Where each stream this module took went; each counts once.
    uint32_t closed;   // tcp_close accepted (first try or retry)
    uint32_t aborted;  // forced: owner abort, deadline, epoch or no slot
    uint32_t lost;     // lwIP's err callback while waiting
    uint32_t released; // the rx entry held no PCB (already lost or ended)
    // Details.
    uint32_t refused;  // tcp_close calls that returned an error
    uint32_t deadline; // aborts because the deadline passed
    uint32_t full;     // aborts because no slot was free
    uint32_t late;     // callbacks for a slot that no longer holds the PCB
    // Closed connections that lwIP had. They are not in the counts above.
    uint32_t expired; // aborted at their deadline
    uint32_t cut;     // aborted by zn_tcp_close_cut()
    zn_tcp_close_slot_t slots[ZN_TCP_CLOSE_SLOTS];
    zn_tcp_close_linger_t linger[MEMP_NUM_TCP_PCB];
} zn_tcp_close_t;

void zn_tcp_close_init(zn_tcp_close_t *c);

// Graceful close of the stream id names in rx. OK once the stream is gone
// from rx: closed, waiting for a retry, or aborted when no slot was free.
// STALE when id names no rx entry, INVALID for a deadline out of range (the
// stream is left alone). A repeated close is STALE and does nothing.
zn_status_t zn_tcp_close_stream(zn_tcp_close_t *c, zn_tcp_rx_t *rx, const zn_identity_t *id,
                                uint32_t now_ms, uint32_t timeout_ms);

// Forced abort of the stream id names in rx. OK or STALE as above.
zn_status_t zn_tcp_close_abort(zn_tcp_close_t *c, zn_tcp_rx_t *rx, const zn_identity_t *id);

// Retries every waiting close and aborts those past their deadline, then
// aborts the closed connections past theirs. Returns how many slots it freed.
uint32_t zn_tcp_close_poll(zn_tcp_close_t *c, uint32_t now_ms);

// Aborts every closed connection that lwIP still has. Returns how many.
uint32_t zn_tcp_close_cut(zn_tcp_close_t *c);

// Aborts every waiting close not from interface_epoch. Returns how many.
uint32_t zn_tcp_close_interface(zn_tcp_close_t *c, uint32_t interface_epoch);

// Aborts every waiting close not from vm_epoch. Returns how many.
uint32_t zn_tcp_close_reset(zn_tcp_close_t *c, uint32_t vm_epoch);

#endif // ZENIBA_NET_TCP_CLOSE_H
