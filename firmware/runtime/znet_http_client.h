// SPDX-License-Identifier: Apache-2.0
//
// Native HTTP/HTTPS client binding (plan row N64): the `znet.request`
// operation of docs/network-design.md "Transport and protocols", HTTP client.
// This file binds Python objects and drives one request per connection over
// the serializer/parser of firmware/src/net/http (through
// firmware/src/net/ffi/http.rs) and a nonblocking transport table.
//
// Guest API:
//
//   znet.request(method, url, headers=None, body=None, timeout_ms=60000)
//       method is "GET", "HEAD", "POST", "PUT", "PATCH" or "DELETE".
//       url is http://host[:port]/path?query or https://... . Userinfo,
//       fragments and IPv6 literals are refused. Host, Content-Length,
//       Transfer-Encoding, Connection and the other generated framing
//       headers are refused in headers. Header names and values are
//       validated by the N62 serializer (token names, visible ASCII values,
//       no CR/LF or other control bytes, bounded counts and lengths).
//       body is None, a bytes-like object, or a declared-length upload
//       writer: an object with `length` (0 to ZNH_BODY_MAX) and either
//       `readinto(buf)` or `read(n)`. A writer is drained when request()
//       is called; a short chunk is allowed, an early end is an error.
//       timeout_ms is the absolute deadline from request() for the whole
//       exchange (head and body), 1 to ZNH_TIMEOUT_MAX.
//
//       Returns a Request async operation object:
//         done() -> bool        True once result() may be called, or failed
//         result() -> Response  raises OSError(EAGAIN) while pending;
//                               raises OSError(ECANCELED) after cancel()
//         cancel()              stops the exchange and releases the transport
//         close()               releases the object; idempotent; finaliser
//         closed                read-only bool
//
//       Response (returned once the response head is complete, any status):
//         status                1xx interim heads are skipped by N63; 200-599
//         headers               tuple of (name bytes, value bytes) pairs
//         header(name) -> bytes or None, case-insensitive, last value
//         readinto(buf) -> n    bytes read, 0 at EOF, None when blocked
//         read(n) -> bytes      b"" at EOF, None when blocked
//         cancel(), close()
//       Non-200 responses carry their body the same way. Nothing redirects,
//       retries, decompresses or forwards credentials. Every call sends
//       exactly one request with Connection: close over one connection.
//
// The binding makes all Python decisions and owns no socket. The service
// table below is the nonblocking transport: DNS, connect and verified TLS
// for https (check_clock is always true; wrong name/time/chain, unset clock
// and any TLS failure fail closed before any request byte), then stream
// reads and writes. The service copies nothing that the binding must keep:
// open() is given the URL host, port and scheme only; the binding writes
// the generated head and body through write().
//
// Service results are 0 or a count on success and -ZNH_E_* on failure. A
// service method may run on either core's dispatcher; it must not call
// back into this file, block or allocate guest memory. state() advances one
// nonblocking transport step and reports pending/ready/failed. read()
// returns 0 with *read == 0 for EOF and sets clean (1 for an orderly FIN or
// TLS close_notify, 0 for a bare transport close); a bare close makes a
// close-delimited HTTPS body fail as truncated in the N63 parser.
//
// Caller duties of the runtime:
//  - znh_bind() once at boot. NULL unbinds; request() then raises ENODEV.
//  - znh_owner_stopped() beside zo_stop_slot() and znh_shutdown() before a
//    soft reset forward to the service as for znet_socket.h. Owner stop,
//    shutdown and znh_reset() also release the stopped owner's (or every)
//    Rust parser slot and invalidate the Request objects that held it.
//  - ZNET_WITH_HTTP adds ZNH_MODULE_ENTRIES to the znet module table. No
//    image defines it yet; the host test does. The default image and V1
//    candidate carry neither this file nor its Rust FFI.

#ifndef ZENIBA_ZNET_HTTP_CLIENT_H
#define ZENIBA_ZNET_HTTP_CLIENT_H

#include <stdbool.h>
#include <stdint.h>

#include "py/obj.h"

#include "net_abi.h"

#define ZNH_BODY_MAX 65536u
#define ZNH_TIMEOUT_DEFAULT 60000u
#define ZNH_TIMEOUT_MAX 600000u
#define ZNH_HEAD_MAX 2048u
#define ZNH_READ_MAX 512u
#define ZNH_RESPONSE_SLOTS 4u

// Service failures, negated. A receiver rejects any other value as
// ZNH_E_IO. They map once, in znet_http_client.c, to port errno values.
#define ZNH_E_AGAIN        1  // EAGAIN
#define ZNH_E_INVAL        2  // EINVAL
#define ZNH_E_BADF         3  // EBADF
#define ZNH_E_NOMEM        4  // ENOMEM
#define ZNH_E_CONNRESET    5  // ECONNRESET
#define ZNH_E_CONNREFUSED  6  // ECONNREFUSED
#define ZNH_E_CONNABORTED  7  // ECONNABORTED
#define ZNH_E_TIMEDOUT     8  // ETIMEDOUT
#define ZNH_E_HOSTUNREACH  9  // EHOSTUNREACH
#define ZNH_E_IO           10 // EIO
#define ZNH_E_CLOCK        11 // EACCES: unset clock on https
#define ZNH_E_CERT_CHAIN   12 // EACCES: untrusted chain
#define ZNH_E_CERT_NAME    13 // EACCES: wrong name
#define ZNH_E_CERT_TIME    14 // EACCES: expired or future certificate
#define ZNH_E_TLS          15 // EACCES: TLS setup/handshake failure
#define ZNH_E_NOSERVICE    16 // ENODEV

#define ZNH_SCHEME_HTTP  0u
#define ZNH_SCHEME_HTTPS 1u

typedef struct {
    // 0 pending, 1 ready, 2 failed (code is -ZNH_E_*).
    uint8_t kind;
    int32_t code;
} znh_state_t;

typedef struct {
    // Creates one transport for the instance and URL host. Starts DNS,
    // connect and (for https) verified TLS. check_clock is 1.
    int32_t (*open)(void *ctx, uint8_t slot, uint32_t generation, uint8_t scheme,
                    const uint8_t *host, uint32_t host_len, uint16_t port,
                    uint32_t check_clock, uint32_t now, zn_identity_t *out);
    // Advances one nonblocking transport step and reports its state.
    int32_t (*state)(void *ctx, const zn_identity_t *id, znh_state_t *out);
    // Writes up to len bytes; partial writes report the count. Would block
    // is -ZNH_E_AGAIN with *written == 0.
    int32_t (*write)(void *ctx, const zn_identity_t *id, const void *buf, uint32_t len,
                     uint32_t *written);
    // Reads up to cap bytes. Returns 0 with *n > 0 for bytes, 0 with *n == 0
    // for EOF (clean tells whether it was orderly), -ZNH_E_AGAIN when empty.
    int32_t (*read)(void *ctx, const zn_identity_t *id, void *buf, uint32_t cap,
                    uint32_t *n, uint8_t *clean);
    // Frees the transport once. STALE or an unknown id is not an error.
    int32_t (*close)(void *ctx, const zn_identity_t *id);
    void (*owner_stopped)(void *ctx, uint8_t slot, uint32_t generation);
    void (*shutdown)(void *ctx);
} znh_service_t;

void znh_bind(const znh_service_t *service, void *ctx);
void znh_owner_stopped(uint8_t slot, uint32_t generation);
void znh_shutdown(void);
void znh_reset(void);

extern const mp_obj_fun_builtin_var_t znh_request_obj;

#define ZNH_MODULE_ENTRIES \
    { MP_ROM_QSTR(MP_QSTR_request), MP_ROM_PTR(&znh_request_obj) },

#endif // ZENIBA_ZNET_HTTP_CLIENT_H
