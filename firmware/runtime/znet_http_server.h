// SPDX-License-Identifier: Apache-2.0
//
// The HTTP server binding of `znet` (plan row N68). This file describes the
// guest API, the transport it needs, the Rust FFI records and the caller
// duties. `znet_http_server.c` is the binding; `firmware/src/net/ffi/http_server.rs`
// forwards to the N67 `Sessions` table, the N65 parser and the N66 reply
// writer. Every exported Rust symbol uses the `znx_http_server_*` prefix, so
// the binding can coexist with the N64 HTTP client (`znx_http_*`).
//
// Guest API, added to `znet` when modznet.c is built with
// `-DZNET_WITH_HTTP_SERVER`:
//
//   znet.http_listen(port=8080, clients=4) -> Server
//       Binds and listens on the current interface. `port` is 1 to 65535 and
//       `clients` is the durable client limit, 1 to 4 (default 4). One
//       transient peer slot remains beyond those durable peers, as in N67.
//       Raises OSError(ENODEV) without a service, OSError(EADDRINUSE) on a
//       port in use, OSError(ENOMEM) when no server slot or peer is free, and
//       ValueError/TypeError for bad arguments. A server belongs to the
//       calling instance; another instance cannot call it.
//   Server.port, Server.clients, Server.closed
//       Read-only attributes.
//   Server.close()
//       Closes the listener and every peer of the server, frees their N67
//       slots and queues one CLOSED event for the owner. A second close is a
//       no-op. The context manager and finaliser close the server too.
//   znet.LINK_UP
//       The initial link record kind (`ZNB_KIND_INITIAL` of modznet.h) for the
//       design example's `event.kind == znet.LINK_UP` test. The modznet
//       record still carries the full snapshot in `value`.
//   znet.REQUEST and znet.CLOSED
//       Event kinds of `znet.events()` (modznet.h). A REQUEST event has the
//       Server object as `source`, the new Request object as `value` and
//       error 0. A CLOSED event has the Server as `source` and None as
//       `value`. Every record is a tuple with `source`, `kind`, `value` and
//       `error` attributes, so the design example works unchanged.
//   Request.method, Request.path
//       Request method and origin-form path (the target before `?`), as str.
//   Request.header(name, default=None) -> str or default
//       The first header with that name, case-insensitively, with surrounding
//       spaces removed. Headers are bounded by the N65 parser limits.
//   Request.readinto(buf[, n]) -> int or None
//       Copies decoded body bytes into a writable buffer, up to its length
//       (or `n`), returning the count, 0 after the end of the body, or None
//       when no body byte is buffered yet and more are still coming. Request
//       bodies are streamed through a bounded per-peer buffer of
//       ZNHT_BODY_BUF bytes (at most 2 KiB): the REQUEST event is delivered as
//       soon as the head is valid (N67 Event::Head), and the handler pulls the
//       body with readinto() while the core 0 step feeds it. When bytes arrive
//       after a readinto() returned None, the binding signals the owner watch
//       again; the callback may run with an empty znet.events() batch and call
//       readinto() on the request it kept. reply() is accepted only once the
//       body is complete (readinto() returned 0).
//   Request.reply(status, body=b"", content_type=None, length=None,
//                 keep_alive=False)
//       Queues a reply through the N66 rules. Without `length`, `body` is
//       empty (no body) or at most 1024 bytes (one-shot). With `length`, the
//       reply declares that many body bytes and `body` must be empty; the
//       caller then offers the body with write() until that many bytes were
//       taken. `keep_alive` asks for persistence, which N67 still refuses on
//       the eighth request or when the peer asked to close. HEAD and bodyless
//       statuses follow N66. An explicit empty content_type raises ValueError.
//       Reply errors raise ValueError; stale requests raise OSError(EBADF).
//   Request.write(data) -> int
//       Accepts up to the next part of a length-declared reply and returns
//       how many bytes were taken (possibly 0 while the head is still being
//       sent or the transport is blocked). It is only valid after a
//       reply(..., length=N) that has not finished; the total taken never
//       passes N. A write that would pass N is refused whole with
//       OSError(EINVAL). The binding flushes at most one N67 step (512 bytes)
//       to the transport per call and keeps any short write for the next step.
//   Request.close()
//       Aborts this peer, frees its N67 slot and marks every object of that
//       peer stale; a later call raises OSError(EBADF). It is allowed on an
//       unreplied request and on a live length-declared (streamed) reply, so
//       a handler that fails after reply(length=N) can abort the peer.
//
// A dropped Request object runs a finaliser that aborts its peer if the
// request was not finished, so a forgotten Request cannot hold a durable
// peer slot until the client disconnects.
//
// A Request carries the owner, the server generation, the service generation,
// the N67 peer token and the request sequence. Any operation after a service
// restart, after the server or peer closed, after the peer's TCP close
// callback, or on an already replied request raises OSError(EBADF) and never
// reaches the current peer.
//
// Transport service (znht_transport_t). The binding decides guest objects,
// event delivery and reply staging. The service behind it supplies one
// listening endpoint per server and accepted TCP streams, modeled in the host
// fixture by a scripted peer model (as N58 modeled the N57 service):
//
//   listen_open(ctx, slot, generation, port, *listener)
//       0 on success; ZNHT_T_BUSY for a port in use, ZNHT_T_NOMEM when no
//       listener is free, another negative value for an I/O failure.
//   listen_close(ctx, listener)
//       Ends the listener and frees it. Queued unaccepted connections are
//       aborted by the transport.
//   accept(ctx, listener, *conn)
//       0 with the next queued connection token, 1 when none is queued, or a
//       negative error. The binding decides the N67 class and closes a
//       refused connection with close().
//   recv(ctx, conn, buf, cap)
//       bytes copied (1 to cap), 0 for peer EOF, ZNHT_T_WOULD_BLOCK, or a
//       negative error. cap is at most ZNHT_READ_STEP.
//   send(ctx, conn, buf, len)
//       bytes taken (0 to len; a short write is allowed), ZNHT_T_WOULD_BLOCK
//       when none can be taken now, or a negative error. Short writes are
//       completed by later znht_step() calls from the retained buffer.
//   close(ctx, conn)
//       Closes the connection and frees its token. It may synchronously call
//       znht_conn_closed(conn), or the runtime calls that from its TCP close
//       callback later; the binding marks the peer closed before calling
//       close(), so both orders are safe and idempotent.
//
// Threading contract. Guest calls can run on either core or slot while
// znht_step() and close callbacks run on core 0 (and znht_conn_closed() may
// run from either core's TCP close callback). All binding state (servers,
// peers, queues, body buffers, service generation, statistics and transport
// token use) is guarded by zno_port_lock(), the short port lock of
// zeniba_net_ops. The lock is never held across MicroPython allocation or an
// exception, across zno_watching()/zo_signal(), or across a transport
// callback that can re-enter znht_conn_closed(); operations that leave the
// lock revalidate their peer/server token afterwards. znht_step() is the
// only caller of the transport stream operations; znht_conn_closed() and the
// object finalisers take the same lock.
//
// Caller duties of the runtime (N45 wires them when the flag is enabled):
//  - znht_bind() once at boot. NULL unbinds and raises ENODEV from
//    http_listen().
//  - znht_step(now) from core 0 with wrapping monotonic milliseconds, between
//    dispatcher turns. It expires peers with that clock, accepts queued
//    connections, feeds input, sends replies and delivers events.
//  - znht_conn_closed(conn) from a TCP close callback after the PCB is gone.
//  - znht_owner_stopped() beside zo_stop_slot() and znht_shutdown() before a
//    soft reset; znht_reset() when the VM starts or the service restarts
//    (this gives a new service generation, so earlier request objects are
//    stale).
//
// Nothing in this file is linked into either image while ZNET_WITH_HTTP_SERVER
// is off.

#ifndef ZENIBA_ZNET_HTTP_SERVER_H
#define ZENIBA_ZNET_HTTP_SERVER_H

#include <stdbool.h>
#include <stdint.h>

#include "py/obj.h"

#include "net_abi.h"
#include "modznet.h"

// The N67 peer slots: four durable plus one transient. Same as MAX_PEERS.
#define ZNHT_MAX_PEERS 5u
// Active servers across both instances. One per opens listener.
#define ZNHT_MAX_SERVERS 4u
// One N67 read or send step in bytes. Equal to schedule::READ_STEP.
#define ZNHT_READ_STEP 512u
// Largest decoded request body accepted per request, equal to
// server_parse::MAX_BODY. Bodies are streamed, never stored whole.
#define ZNHT_BODY_MAX 65536u
// Bounded decoded-body buffer retained per peer. At most 2 KiB, so five
// peers add 10 KiB, not the 320 KiB a full-body buffer per peer would need.
#define ZNHT_BODY_BUF 2048u
// Largest one-shot reply body, equal to reply::MAX_ONE_SHOT.
#define ZNHT_REPLY_MAX 1024u
// Events retained per owner slot waiting for znet.events().
#define ZNHT_EVENTS_MAX 16u

// Event kinds exposed as znet.REQUEST and znet.CLOSED. 0 to 2 are the modznet
// kinds in modznet.h.
#define ZNHT_EVENT_REQUEST 3
#define ZNHT_EVENT_CLOSED 4

// Transport return values.
#define ZNHT_T_BUSY (-1)
#define ZNHT_T_NOMEM (-2)
#define ZNHT_T_WOULD_BLOCK (-3)
#define ZNHT_T_IO (-4)

// Session FFI errors, matching firmware/src/net/ffi/http_server.rs.
#define ZNHT_E_INVAL (-1)
#define ZNHT_E_FULL (-2)
#define ZNHT_E_STALE (-3)
#define ZNHT_E_STATE (-4)
#define ZNHT_E_REPLY (-5)
#define ZNHT_E_OUTPUT (-6)
#define ZNHT_E_IO (-7)
#define ZNHT_E_NOTFOUND (-8)

typedef struct {
    int32_t (*listen_open)(void *ctx, uint8_t slot, uint32_t generation, uint16_t port, uint32_t *listener);
    void (*listen_close)(void *ctx, uint32_t listener);
    int32_t (*accept)(void *ctx, uint32_t listener, uint32_t *conn);
    int32_t (*recv)(void *ctx, uint32_t conn, void *buf, uint32_t cap);
    int32_t (*send)(void *ctx, uint32_t conn, const void *buf, uint32_t len);
    void (*close)(void *ctx, uint32_t conn);
} znht_transport_t;

typedef struct {
    uint32_t servers_open;
    uint32_t servers_closed;
    uint32_t peers_open;
    uint32_t accepted;
    uint32_t refused;
    uint32_t requests;
    uint32_t rejected;
    uint32_t peers_closed;
    uint32_t transport_closes;
    uint32_t events_dropped;
    uint32_t bad_result;
} znht_stats_t;

void znht_bind(const znht_transport_t *transport, void *ctx);
void znht_step(uint32_t now);
void znht_reset(void);
void znht_shutdown(void);
void znht_owner_stopped(uint8_t slot, uint32_t generation);
void znht_conn_closed(uint32_t conn);
znht_stats_t znht_stats(void);

// Appends up to `max` HTTP events of the owner to the znet.events() list and
// returns that list. Call it even with `max == 0`: it re-signals the owner
// watch when events remain queued. Declared in modznet.c's build path under
// ZNET_WITH_HTTP_SERVER.
mp_obj_t znht_append_events(uint8_t slot, uint32_t generation, mp_obj_t list, uint32_t max);

extern const mp_obj_fun_builtin_var_t znht_http_listen_obj;

// Entries for the znet module table (modznet.c, with ZNET_WITH_HTTP_SERVER).
#define ZNET_HTTP_SERVER_ENTRIES \
    { MP_ROM_QSTR(MP_QSTR_http_listen), MP_ROM_PTR(&znht_http_listen_obj) }, \
    { MP_ROM_QSTR(MP_QSTR_REQUEST), MP_ROM_INT(ZNHT_EVENT_REQUEST) }, \
    { MP_ROM_QSTR(MP_QSTR_CLOSED), MP_ROM_INT(ZNHT_EVENT_CLOSED) }, \
    { MP_ROM_QSTR(MP_QSTR_LINK_UP), MP_ROM_INT(ZNB_KIND_INITIAL) },

#endif // ZENIBA_ZNET_HTTP_SERVER_H
