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
//       Marks the listener and every peer of the server closed and queues one
//       CLOSED event for the owner. Their transport closes are deferred to
//       core 0 in the next znht_step(); a later http_listen() on the same port
//       succeeds once that step has run. A second close is a no-op. The
//       context manager and finaliser close the server too.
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
//       readinto() on the request it kept. When the 2 KiB buffer is full
//       (room == 0) the step stops decoding further input into it; one
//       received chunk of at most ZNHT_READ_STEP stays in the peer's read
//       buffer until readinto() frees space and marks the step pending
//       again. A zero-length buffer before the body is complete returns None,
//       not 0 (which means end-of-body). reply() is accepted only once the
//       body is complete (readinto() returned 0); replying earlier raises
//       RuntimeError, not OSError(EBADF).
//   Request.reply(status, body=b"", content_type=None, length=None,
//                 keep_alive=False, headers=())
//       Queues a reply through the N66 rules. Without `length`, `body` is
//       empty (no body) or at most 1024 bytes (one-shot). With `length`, the
//       reply declares that many body bytes and `body` must be empty; the
//       caller then offers the body with write() until that many bytes were
//       taken. `keep_alive` asks for persistence, which N67 still refuses on
//       the eighth request or when the peer asked to close. HEAD and bodyless
//       statuses follow N66. An explicit empty content_type raises ValueError.
//       Reply errors raise ValueError; stale requests raise OSError(EBADF).
//       `headers` is a tuple or list of (name, value) pairs of str, each pair a
//       tuple or list, at most 8 pairs. The names and values together are at
//       most 512 bytes; the ": " and CRLF of the lines do not count. They are
//       sent in order, after Content-Type and before Content-Length. A name is
//       an HTTP token of at most 64 bytes and not Content-Length,
//       Transfer-Encoding, Connection, Keep-Alive, Proxy-Connection, TE,
//       Trailer, Upgrade or Content-Type, in any case. A value is at most 256
//       bytes of visible ASCII, with spaces or tabs inside only; it may be
//       empty. A breach raises ValueError and a wrong type TypeError. Nothing
//       is sent then and the request can still be answered. The largest head
//       fits the peer's head buffer.
//   Request.write(data) -> int
//       Accepts up to the next part of a length-declared reply into the
//       peer's bounded transmit buffer and returns how many bytes were taken
//       (possibly 0 while the head is still being sent or the transmit
//       buffer is full). It is only valid after a reply(..., length=N) that
//       has not finished; the total taken never passes N. A write that would
//       pass N is refused whole with OSError(EINVAL). Guest code never calls
//       the transport: znht_step() flushes at most one N67 step (512 bytes)
//       per transport send and keeps any short write for the next step.
//   Request.close()
//       Marks the peer stale at once and sets its close/abort flag; a later
//       call raises OSError(EBADF). The transport close is deferred to core 0
//       and runs in znht_step() after any transport call for that token has
//       returned. It is allowed on an unreplied request and on a live
//       length-declared (streamed) reply, so a handler that fails after
//       reply(length=N) can abort the peer.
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
//       0 with the next queued connection token, 1 when none is queued or
//       the transport can hold no more, or a negative error. The binding asks
//       only while it has a session for the connection, so the others stay
//       queued in the transport, which ends them after its own deadline. It
//       takes one per server in turn. It decides the N67 class and closes a
//       connection it cannot take after all with close().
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
//       close(), so both orders are safe and idempotent. Tokens supplied by
//       accept() are non-zero; a listener is tracked by an explicit open flag
//       so a zero listener token is not confused with no listener.
//
// Threading contract. Guest calls can run on either core or slot while
// znht_step() runs on core 0 (and znht_conn_closed() may run from either
// core's TCP close callback). All binding state (servers, the listener table,
// peers, queues, bounded tx/body buffers, service generation, statistics and
// transport request flags) is guarded by zno_port_lock(), the short port lock
// of zeniba_net_ops. The lock is never held across MicroPython allocation or
// an exception, across zno_watching()/zo_signal(), or across a transport
// callback that can re-enter guest code or znht_conn_closed().
//
// Every transport operation (send, recv, accept, close, listen_close) runs on
// core 0 inside znht_step(). listen_open() is the one synchronous bind on the
// guest call so http_listen() can report EADDRINUSE. Guest calls from any core
// (Request.write/reply/close, Server.close, finalisers, readinto) only mutate
// binding state under the port lock: append to the peer's bounded transmit
// buffer, set close/abort/listener-close request flags, and set the step
// pending flag. They never call a transport callback. Deferred closes run in
// znht_step() only after any transport call for that token has returned.
// peer_tx_flush() runs only from znht_step(); it drops the lock around
// tr->send with a per-peer tx epoch/in-flight marker, applies the result only
// after revalidating the peer token and epoch, and guards took <= tx_len so
// the buffer length can never underflow.
//
// Server lifetime. The C server table owns the listener and its open flag.
// An open Server wrapper is not rooted, so dropping it runs its finaliser,
// which requests the listener and peer closes; those transport closes run on
// core 0 in the next znht_step(). Only Server objects still referenced by a
// queued REQUEST or CLOSED event remain rooted in znht_roots.
//
// Caller duties of the runtime (N45 wires them when the flag is enabled):
//  - znht_bind() once at boot. NULL unbinds and raises ENODEV from
//    http_listen().
//  - znht_step(now) from core 0 with wrapping monotonic milliseconds, between
//    dispatcher turns. It expires peers with that clock, accepts queued
//    connections while a session is free, feeds input, sends replies and
//    delivers events.
//  - znht_conn_closed(conn) from a TCP close callback after the PCB is gone.
//  - znht_owner_stopped() beside zo_stop_slot() and znht_shutdown() before a
//    soft reset; znht_reset() when the VM starts or the service restarts
//    (this gives a new service generation, so earlier request objects are
//    stale). These request deferred closes; the next znht_step() performs
//    them on core 0.
//  - Observe znht_step_pending() after guest calls set it, so the core 0 loop
//    can run znht_step() soon; it is cleared at the start of each step.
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
// The durable ones among them. Same as PERSISTENT in session.rs.
#define ZNHT_MAX_DURABLE 4u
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
// App headers of one reply: pairs, and bytes of names and values together.
#define ZNHT_APP_HEADERS_MAX 8u
#define ZNHT_APP_HEADER_BYTES 512u
// Events retained per owner slot waiting for znet.events().
#define ZNHT_EVENTS_MAX 16u

// The answer deadline (CTF28), for the images and test ports that define
// ZNHT_ANSWER_DEADLINE. A complete request without a reply head, and a length
// reply whose app has bytes left to write, are closed this long after the
// request's completion or the last byte the app gave. Why 45 s:
// docs/ctf-network.md#the-answer-deadline.
#ifdef ZNHT_ANSWER_DEADLINE
#define ZNHT_ANSWER_MS 45000u
#endif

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

// Snapshot of one Server wrapper for the N76 discovery binding
// (znet_discovery.c). A server is private to this module; the binding uses
// this helper instead of reaching into its fields. znd_server_ref_locked()
// requires zno_port_lock() held, so validation and the following reservation
// share one lock section. `owned` follows owner_ok(): true for the owning
// instance and for system code with no bound instance.
typedef struct {
    bool open;
    bool listener_open;
    bool owned;
    uint8_t slot;             // owner process slot
    uint32_t owner_generation;
    uint16_t port;
    uint8_t server_slot;
    uint32_t server_generation;
    uint32_t listener;        // transport listener token
} znd_server_ref_t;

bool znd_server_ref_locked(mp_obj_t server, znd_server_ref_t *out);

// Identity of one server wrapper, for the N78 portal binding. A server is a
// private object of this module; znet_portal.c uses these helpers instead of
// reaching into its fields. znht_server_info() and znht_server_caller_owns()
// take the port lock themselves; the *_locked helpers require the caller to
// hold it (zno_port_lock()) so validation and later publication can share one
// lock section.
typedef struct {
    bool open;
    uint8_t slot;             // owner process slot
    uint32_t owner_generation;
    uint16_t port;
    uint8_t server_slot;
    uint32_t server_generation;
} znht_server_info_t;

bool znht_server_info(mp_obj_t server, znht_server_info_t *out);
// True only when `server` belongs to the instance bound to the calling thread.
bool znht_server_caller_owns(mp_obj_t server);
// Locked variants: the caller holds the port lock across the query and the
// following state checks and request publication. `owned` reports caller
// ownership like znht_server_caller_owns() when non-NULL.
bool znht_server_query_locked(mp_obj_t server, znht_server_info_t *out, bool *owned);
// True only when the server entry is still used and open with exactly this
// slot, server generation, owner slot and owner generation. The caller holds
// the port lock.
bool znht_server_live_locked(uint8_t server_slot, uint32_t server_generation,
                             uint8_t owner_slot, uint32_t owner_generation);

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
bool znht_step_pending(void);
znht_stats_t znht_stats(void);

// Appends up to `max` HTTP events of the owner to the znet.events() list and
// returns that list. Call it even with `max == 0`: it re-signals the owner
// watch when events remain queued. Declared in modznet.c's build path under
// ZNET_WITH_HTTP_SERVER. When WebSocket or discovery events share the same
// znet.events() batch, modznet.c stages every source, commits after all
// appends succeed, or rolls back every source if one raises, so all event
// sources keep their popped events.
mp_obj_t znht_append_events(uint8_t slot, uint32_t generation, mp_obj_t list, uint32_t max);
void znht_append_events_stage(uint8_t slot, uint32_t generation, mp_obj_t list, uint32_t max);
void znht_append_events_commit(uint8_t slot, uint32_t generation);
void znht_append_events_rollback(uint8_t slot, uint32_t generation);

#ifdef ZNET_WITH_WS
// Internal hooks for znet_ws.c (plan row N72). The request helpers assume the
// caller holds no port lock unless their name ends in _locked.
typedef struct {
    uint32_t service;
    uint32_t sequence;
    uint8_t owner_slot;
    uint32_t owner_generation;
    uint8_t server_slot;
    uint32_t server_generation;
    uint8_t peer_slot;
    uint32_t peer_generation;
} znht_request_key_t;

bool znht_ws_request_owner_ok(mp_obj_t request);
// Called with the port lock held.
bool znht_ws_request_key_locked(mp_obj_t request, znht_request_key_t *out);
bool znht_ws_request_commit_locked(mp_obj_t request, const uint8_t *reply, uint32_t reply_len,
    bool accepted);
uint32_t znht_ws_now_locked(void);
bool znht_ws_peer_abort_request_locked(uint32_t service, uint8_t peer_slot,
    uint32_t peer_generation, bool emit_closed);
#endif

#ifdef ZNHT_TEST
// Test-only lock-coverage hooks, never compiled into an image build.
enum {
    ZNHT_TEST_MUT_REPLY = 1,
    ZNHT_TEST_MUT_WRITE,
    ZNHT_TEST_MUT_CLOSE,
    ZNHT_TEST_MUT_SERVER_CLOSE,
    ZNHT_TEST_MUT_REQUEST_FINALISER,
    ZNHT_TEST_MUT_SERVER_FINALISER,
    ZNHT_TEST_MUT_READINTO,
    ZNHT_TEST_MUT_STEP,
};
void znht_test_note_mutation(uint8_t op);
void znht_test_fail_append_after(uint32_t count);
#define ZNHT_TEST_MUTATION(op) znht_test_note_mutation(op)
#else
#define ZNHT_TEST_MUTATION(op) ((void)0)
#endif

extern const mp_obj_fun_builtin_var_t znht_http_listen_obj;

// Entries for the znet module table (modznet.c, with ZNET_WITH_HTTP_SERVER).
#define ZNET_HTTP_SERVER_ENTRIES \
    { MP_ROM_QSTR(MP_QSTR_http_listen), MP_ROM_PTR(&znht_http_listen_obj) }, \
    { MP_ROM_QSTR(MP_QSTR_REQUEST), MP_ROM_INT(ZNHT_EVENT_REQUEST) }, \
    { MP_ROM_QSTR(MP_QSTR_CLOSED), MP_ROM_INT(ZNHT_EVENT_CLOSED) }, \
    { MP_ROM_QSTR(MP_QSTR_LINK_UP), MP_ROM_INT(ZNB_KIND_INITIAL) },

#endif // ZENIBA_ZNET_HTTP_SERVER_H
