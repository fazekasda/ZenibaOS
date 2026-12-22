// SPDX-License-Identifier: Apache-2.0
//
// The production transport of the HTTP server binding (task CTF11). It fills
// znht_transport_t (znet_http_server.h) with the raw lwIP leaves of
// firmware/net: tcp_listen (N54), tcp_rx (N31), tcp_tx (N32) and tcp_close
// (N33). The native network service owns the receive and close tables and
// lends them; this file owns the listener table and one transmit record per
// connection.
//
// Only the tufty2350-ctf image compiles it. The service reaches it through
// experiment/netnative/patches/ctf11-service-http.patch and the runtime
// through ctf11-runtime-http.patch.
//
// Cores. The leaves run on core 0 with the port lock held. znht_step() runs
// there, so accept, recv, send and both closes are direct calls. listen_open()
// is the one call http_listen() makes on the caller's core. On core 0 it runs
// at once. From core 1 it goes through a one-place mailbox: core 1 posts the
// port and waits, and core 0 answers in znhl_step(). Nothing but the
// published words is shared, and core 1 never enters lwIP. The wait is
// bounded by ZNHL_WAIT_MS. After it the request is withdrawn and http_listen()
// raises OSError(EIO); nothing was opened then. An answer nobody collects
// (core 1 was retired while it waited) is closed by a later step.
//
//   IDLE   -> POSTED   core 1, after it wrote the request
//   POSTED -> TAKEN    core 0
//   TAKEN  -> DONE     core 0, after it wrote the answer
//   DONE   -> IDLE     core 1 collects it, or core 0 after ZNHL_WAIT_MS
//   POSTED -> IDLE     core 1 withdraws it, or core 0 when the service stops
//
// Interface. The service reports the interface epoch and the address of the
// link it runs with znhl_interface(). A listener binds that address. An older
// epoch's listener ends: its accept() then fails, the guest's Server stays
// open with no listener behind it, and a new http_listen() on the same port
// works once the link is up. Without an address listen_open() fails and
// http_listen() raises OSError(EIO). An access point needs the same call with
// its own epoch and address and nothing else here.
//
// Indices. Streams use receive table indices from ZNHL_RX_FIRST, clear of the
// service's transfers (1 and 2). tx_sent and tx_poll of the service forward
// those indices to znhl_tx_sent() and znhl_tx_poll().
//
// Tokens. A listener or connection token is its place in the low byte and a
// 24-bit counter above it, never zero. A call with a token that no longer
// names its entry does nothing or returns ZNHT_T_IO.
//
// Close. close() is N33's graceful close: a FIN after the queued reply bytes,
// or a reset when the peer sent bytes that nobody read.

#ifndef ZENIBA_ZNET_HTTP_LWIP_H
#define ZENIBA_ZNET_HTTP_LWIP_H

#include <stdbool.h>
#include <stdint.h>

#include "../net/net_abi.h"
#include "../net/tcp_close.h"
#include "../net/tcp_rx.h"

// One connection more than the binding has peers: it accepts a connection
// before it refuses it.
#define ZNHL_LISTENERS 4u
#define ZNHL_CONNS 6u
#define ZNHL_RX_FIRST 8u

#ifndef ZNHL_WAIT_MS
#define ZNHL_WAIT_MS 200u
#endif

// What the service lends while it runs. identity() makes a system identity of
// the current VM and interface epoch for an index, with a new sequence.
typedef struct {
    zn_tcp_rx_t *rx;
    zn_tcp_close_t *close;
    zn_identity_t (*identity)(uint32_t index);
} znhl_port_t;

typedef struct {
    uint32_t opened;    // listeners opened
    uint32_t refused;   // listen_open() answers other than 0
    uint32_t remote;    // requests core 0 answered for core 1
    uint32_t withdrawn; // requests core 1 gave up on before core 0 took them
    uint32_t expired;   // answers nobody collected
    uint32_t ended;     // listeners ended by an interface change
    uint32_t accepted;  // connections given to the binding
    uint32_t full;      // accepts put off because every connection was in use
} znhl_stats_t;

// All of these run on core 0.
//
// start: after the service's tables are up. Resets the binding, binds the
// transport. stop: before the service resets its tables. Closes every server
// and connection of the binding, then unbinds. Both are safe to repeat.
void znhl_start(const znhl_port_t *port);
void znhl_stop(uint32_t now);
// The link: its interface epoch and its IPv4 address in network order, 0
// without one. Cheap when nothing changed.
void znhl_interface(uint32_t epoch, uint32_t address);
// Once per service step, after the leaves were polled: one znht_step(), then
// the mailbox.
void znhl_step(uint32_t now);

// The receive table's hooks, with the port lock held.
uint32_t znhl_tx_sent(uint16_t index, struct tcp_pcb *pcb, uint16_t len);
uint32_t znhl_tx_poll(uint16_t index, struct tcp_pcb *pcb);

znhl_stats_t znhl_stats(void);

#endif // ZENIBA_ZNET_HTTP_LWIP_H
