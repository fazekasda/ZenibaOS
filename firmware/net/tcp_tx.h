// SPDX-License-Identifier: Apache-2.0
//
// Raw lwIP TCP stream send (plan row N32). Internal to firmware/net: no
// guest code and no Rust code includes it, and nothing here is part of the
// ABI in net_abi.h.
//
// One zn_tcp_tx_t per established stream. It holds no PCB and installs no
// lwIP handler: the PCB comes from zn_tcp_connect_take (N30) or an accept,
// and the stream's common context (shared with receive, N31, and close,
// N33) owns tcp_arg, tcp_recv, tcp_err, tcp_sent and tcp_poll. That
// context's sent and poll callbacks forward here:
//
//   zn_tcp_tx_init()     before the first write, when the stream starts.
//   zn_tcp_tx_write()    copies up to len bytes into lwIP and flushes.
//   zn_tcp_tx_sent()     from the context's tcp_sent callback, with its len.
//   zn_tcp_tx_poll()     from the context's tcp_poll callback.
//   zn_tcp_tx_drained()  every accepted byte was acknowledged (for N33).
//
// zn_tcp_tx_sent and zn_tcp_tx_poll return ZN_TCP_TX_WAKE_* flags and call
// nothing themselves; the context turns them into a signal for its index.
// A context that serves N33 as well reads zn_tcp_tx_drained after the sent
// forward. Neither touches the PCB's handlers or arg.
//
// After zn_tcp_connect_take the caller reads the connect result (peer_fin)
// before take and installs the context's handlers under the same port lock
// as take, so no lwIP callback runs between them.
//
// Writes. A write never blocks and never retries inside. It accepts
// min(len, tcp_sndbuf) bytes (tcp_sndbuf is at most 0xffff) with
// TCP_WRITE_FLAG_COPY, so the caller's buffer is free when the call returns,
// and reports the count; a short write is normal. Nagle decides whether the
// bytes leave at once (tcp_output_nagle), as in V1. A write that accepted
// nothing returns WOULD_BLOCK and arms the wakeup:
//
//   - the send buffer is full (tcp_sndbuf 0), or
//   - tcp_write gave ERR_MEM with space left: the segment queue
//     (TCP_SND_QUEUELEN, MEMP_NUM_TCP_SEG) or the pbuf heap is exhausted.
//     lwIP queued nothing; the write flushes with tcp_output and returns.
//     If that tcp_output fails, the write returns its error instead (V1).
//
// The caller offers the same bytes again after a wake. lwIP queues all or
// nothing per tcp_write, so no byte is ever queued twice. V1 modlwip with
// the P07 patch does the same for a non-blocking socket (EAGAIN after one
// tcp_write and one tcp_output). V1 oddity kept: len 0 is WOULD_BLOCK when
// tcp_sndbuf is 0 and OK with 0 bytes otherwise. V1 checks the socket's
// error state first; that check belongs to the common context.
//
// Difference from V1: when tcp_write accepted the bytes but tcp_output
// failed, V1 returns the output error although the bytes stay queued, so a
// retry would send them twice. Here the write reports the count as accepted
// and keeps the output error in last_output_err; lwIP's timers send the
// queued bytes later.
//
// Wakeup. An armed stream wakes once (ZN_TCP_TX_WAKE_WRITABLE) on an ACK
// (sent) or a poll when lwIP would accept a byte again: tcp_sndbuf > 0 and
// the segment queue below TCP_SND_QUEUELEN. A pbuf shortage with neither
// limit reached wakes at the next sent or poll; the caller then retries and
// may be armed again. An unarmed stream gets no wake.
//
// Locks. Every function runs on core 0 with the port (lwIP) lock held, the
// same context as the lwIP callbacks.
#ifndef ZENIBA_NET_TCP_TX_H
#define ZENIBA_NET_TCP_TX_H

#include <stdint.h>

#include "lwip/tcp.h"
#include "net_abi.h"

// Wake flags from zn_tcp_tx_sent and zn_tcp_tx_poll.
#define ZN_TCP_TX_WAKE_WRITABLE 1u // a write that got WOULD_BLOCK may progress
#define ZN_TCP_TX_WAKE_DRAINED  2u // the last accepted byte was acknowledged

typedef struct {
    uint32_t accepted;  // bytes tcp_write took, total (wraps)
    uint32_t acked;     // bytes the peer acknowledged, total (wraps)
    uint32_t in_flight; // accepted and not yet acknowledged
    uint32_t full;      // writes refused because tcp_sndbuf was 0
    uint32_t mem;       // writes refused with ERR_MEM and space left
    uint32_t wakes;     // WRITABLE wakes given
    int8_t last_output_err; // the last tcp_output result, ERR_OK if none failed
    uint8_t armed;          // a write returned WOULD_BLOCK since the last wake
} zn_tcp_tx_t;

void zn_tcp_tx_init(zn_tcp_tx_t *tx);

// Copies up to len bytes from buf. *written gets the count accepted, 0 on
// any other result. OK with *written > 0, or with 0 for len 0. WOULD_BLOCK
// when nothing fit (armed, see above). CLOSED when the PCB is NULL or lwIP
// refuses the state (ERR_CONN once the local side closed). NO_SPACE or IO
// when the flush after ERR_MEM failed or tcp_write gave another error.
// INVALID for a NULL tx or written, or a NULL buf with len > 0.
zn_status_t zn_tcp_tx_write(zn_tcp_tx_t *tx, struct tcp_pcb *pcb, const void *buf,
                            uint32_t len, uint32_t *written);

// The context's tcp_sent callback forwards its len here. Returns wake flags.
uint32_t zn_tcp_tx_sent(zn_tcp_tx_t *tx, struct tcp_pcb *pcb, uint16_t len);

// The context's tcp_poll callback forwards here. Flushes queued bytes when
// the stream is armed and returns wake flags.
uint32_t zn_tcp_tx_poll(zn_tcp_tx_t *tx, struct tcp_pcb *pcb);

// 1 when every accepted byte was acknowledged.
int zn_tcp_tx_drained(const zn_tcp_tx_t *tx);

#endif // ZENIBA_NET_TCP_TX_H
