// SPDX-License-Identifier: Apache-2.0
//
// The inbound WebSocket server binding of `znet` (plan row N72). This file
// describes the guest API, the internal hooks of the HTTP server peer slot
// and the caller duties. `znet_ws.c` is the binding; it uses the thin Rust FFI
// `firmware/src/net/ffi/ws.rs` over the N69 `upgrade.rs`, N70 `frame.rs` and
// N71 `output.rs` rules. There is no outbound WebSocket client.
//
// Guest API, added when modznet.c is built with `-DZNET_WITH_WS`, which also
// needs `-DZNET_WITH_HTTP_SERVER`:
//
//   Request.upgrade_websocket(path=None, origin=None, protocols=None,
//                             hosts=None) -> Peer or None
//       Upgrades the live HTTP request peer into a WebSocket peer without
//       another PCB or listener. `path` defaults to the request path and is
//       compared exactly; `origin`, `protocols` and `hosts` are optional single
//       strings/bytes or sequences (at most 8 each). `origin=None` accepts any
//       or no Origin; a list uses OriginPolicy::ListedOrAbsent (a missing
//       Origin is allowed for non-browser clients, any present Origin must be
//       listed). `protocols` is the server preference order; the selected one
//       is exposed as `peer.protocol` (str or None). `hosts` is the allowed
//       Host list; None accepts any Host the parser accepted.
//       On success the 101 response is queued natively on the SAME peer and
//       the returned Peer object is live. On refusal the native error status
//       (400, 403, 404, 405 with Allow: GET, or 426 with Sec-WebSocket-Version:
//       13) is queued, the connection closes after it and the call returns
//       None with no WebSocket state. The Request and its object become stale
//       either way. Bytes already read after the head stay in the peer input
//       and are fed to the frame decoder after the 101.
//   Peer.protocol
//       Selected subprotocol str, or None.
//   Peer.closed
//       True once the peer object is stale or its connection closed.
//   Peer.send_text(text), Peer.send_bytes(data)
//       Queues one complete message of at most ZNWS_MESSAGE_MAX bytes in the
//       bounded per-peer output (one pending message, N71). Text must be str;
//       bytes accepts a bytes-like object. A full queue raises
//       OSError(EAGAIN) and a WRITABLE event fires when the message has left.
//       An oversize message raises ValueError; a stale peer raises
//       OSError(EBADF) and never writes to the current slot occupant.
//   Peer.close(code=1000, reason="")
//       Starts the native close handshake with its deadline.
//   znet.TEXT, znet.BINARY, znet.WRITABLE, znet.CLOSED
//       Event kinds of znet.events(). TEXT/BINARY have the Peer as `source`
//       and the message (str/bytes) as `value`; WRITABLE and CLOSED have the
//       Peer as `source` and None as `value`. WRITABLE is a per-peer pending
//       flag set when the peer is ready and after each message drains, and
//       is cleared if the peer closes first. CLOSED is queued once per peer
//       when its connection ends, including server close and teardown, from a
//       per-owner closed ring whose capacity reserves one entry per active
//       peer. Controls are not event-queue entries: they cannot be dropped
//       or displaced by data or by stale controls for closed/reused peers,
//       and a CLOSED event is delivered only after that peer's queued
//       TEXT/BINARY events. TEXT/BINARY use a 16-entry data queue; when it or
//       the 8 KiB payload pool is full, znws_read_locked consumes no input
//       (TCP backpressure) until the owner drains space.
//   Peer finaliser
//       Dropping the last reference to a live Peer requests its transport
//       close; the CLOSED event of a finalised peer is not queued.
//
// HTTP server hooks (all except znws_deliver_signals are called with the port
// lock held; znws_deliver_signals is called without it and takes it itself):
//   znws_open_locked()        after a successful upgrade, tie the WS state to
//                             the peer object and queue the initial WRITABLE.
//   znws_peer_abort_locked()  invalidate the token and queue CLOSED unless
//                             silent. Called from the HTTP peer abort/finalise
//                             path so stale sends fail at once.
//   znws_check_locked / znws_take_chunk_locked / znws_send_result_locked /
//   znws_note_blocked_locked / znws_read_locked
//                             the core 0 step's protocol operations; the HTTP
//                             server still owns every transport call.
//   znws_clear_all / znws_owner_stopped
//                             teardown under the port lock.
//   znws_deliver_signals()    deliver pending owner signals without the lock.
//
// Threading. State is guarded by zno_port_lock(), as in N68. Transport calls
// remain in znet_http_server.c's core 0 step; guest calls only mutate state
// and queue native events. No call allocates or runs guest code under the
// lock. Nothing in this file links into either image while ZNET_WITH_WS is off.
//
// Memory budget (measure on the badge before any image enables ZNET_WITH_WS):
// the per-owner 16-entry data queue holds only descriptors (~28 B each, ~0.9 KiB
// for both owners); TEXT/BINARY payloads live in one shared 4 * ZNWS_MESSAGE_MAX
// payload pool (8 KiB plus a 128 B block map). Controls use no queue entries:
// the five-peer table has a pending WRITABLE flag and a 32-entry per-owner
// closed ring (~28 B + 8 B root each, ~2.3 KiB for both owners, plus ~0.3 KiB
// batch roots). Inline 2048-byte payloads per queue entry used ~32 KiB per owner
// slot before this pool. The ws_peers table is ~0.25 KiB; znws_read_locked has
// a ~2.1 KiB stack frame (payload plus step) and znws_append_events keeps up to
// 16 popped descriptors and copies one ~2 KiB payload on its stack. The Rust
// slot table behind ffi/ws.rs adds its own five-slot output and reassembly
// buffers.

#ifndef ZENIBA_ZNET_WS_H
#define ZENIBA_ZNET_WS_H

#include <stdbool.h>
#include <stdint.h>

#include "py/obj.h"

#include "modznet.h"
#include "znet_http_server.h"

#define ZNWS_MESSAGE_MAX 2048u
#define ZNWS_CLOSE_MS 5000u
#define ZNWS_STALL_MS 10000u
#define ZNWS_MAX_LIST 8u
#define ZNWS_EVENTS_MAX 16u

// Event kinds exposed as znet.TEXT, znet.BINARY and znet.WRITABLE. CLOSED is
// ZNHT_EVENT_CLOSED (4) shared with the HTTP server entries.
#define ZNWS_EVENT_TEXT 5
#define ZNWS_EVENT_BINARY 6
#define ZNWS_EVENT_WRITABLE 7
#define ZNWS_EVENT_CLOSED ZNHT_EVENT_CLOSED

// FFI error values, matching firmware/src/net/ffi/ws.rs.
#define ZNWS_E_INVAL (-1)
#define ZNWS_E_STALE (-2)
#define ZNWS_E_FULL (-3)
#define ZNWS_E_STATE (-4)
#define ZNWS_E_TOO_BIG (-5)
#define ZNWS_E_OUT (-6)

// Request.upgrade_websocket builtin, declared for the Request locals table in
// znet_http_server.c.
extern const mp_obj_fun_builtin_var_t znws_request_upgrade_obj;

// Appends up to `limit - len(list)` queued WebSocket events of this owner to
// the znet.events() list and returns that list. Call after znht_append_events
// from modznet.c; never called for another owner's list.
mp_obj_t znws_append_events(uint8_t slot, uint32_t generation, mp_obj_t list, uint32_t limit);

// HTTP server hooks. All except znws_deliver_signals assume zno_port_lock() is
// held by the caller; znws_deliver_signals must be called without the lock and
// takes it itself.
int32_t znws_open_locked(uint32_t service, uint8_t slot, uint32_t generation,
    uint8_t owner_slot, uint32_t owner_generation, uint8_t server_slot,
    uint32_t server_generation, const uint8_t *protocol, uint32_t protocol_len,
    mp_obj_t obj);
bool znws_peer_abort_locked(uint32_t service, uint8_t slot, uint32_t generation, bool emit_closed);
int32_t znws_check_locked(uint32_t service, uint8_t slot, uint32_t generation, uint32_t now);
int32_t znws_take_chunk_locked(uint32_t service, uint8_t slot, uint32_t generation,
    uint8_t *buf, uint32_t cap, uint32_t *out_len);
int32_t znws_send_result_locked(uint32_t service, uint8_t slot, uint32_t generation,
    uint32_t took, uint32_t now);
void znws_note_blocked_locked(uint32_t service, uint8_t slot, uint32_t generation, uint32_t now);
int32_t znws_read_locked(uint32_t service, uint8_t slot, uint32_t generation, uint32_t now,
    const uint8_t *input, uint32_t in_len, uint32_t *consumed);
void znws_clear_all(void);
void znws_owner_stopped(uint8_t slot, uint32_t generation);
void znws_deliver_signals(void);

#ifdef ZNHT_TEST
void znht_test_alloc_hook(void);
void znws_test_fail_append_after(uint32_t count);
#endif

// Entries for the znet module table (modznet.c, with ZNET_WITH_WS).
#define ZNET_WS_ENTRIES \
    { MP_ROM_QSTR(MP_QSTR_TEXT), MP_ROM_INT(ZNWS_EVENT_TEXT) }, \
    { MP_ROM_QSTR(MP_QSTR_BINARY), MP_ROM_INT(ZNWS_EVENT_BINARY) }, \
    { MP_ROM_QSTR(MP_QSTR_WRITABLE), MP_ROM_INT(ZNWS_EVENT_WRITABLE) },

#endif // ZENIBA_ZNET_WS_H
