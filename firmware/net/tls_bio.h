// SPDX-License-Identifier: Apache-2.0
//
// Nonblocking Mbed TLS transport over a raw lwIP TCP stream (plan row N35).
// Internal to firmware/net: no guest code and no Rust code includes it, and
// nothing here is part of the ABI in net_abi.h.
//
// One zn_tls_bio_t per TLS stream. It joins an mbedtls_ssl_context that the
// TLS client (N36) configured to a stream that receive (N31, tcp_rx.h) owns
// and send (N32, tcp_tx.h) writes to:
//
//   zn_tls_bio_init()         names the stream by identity and installs the
//                             send and receive callbacks on the context.
//   zn_tls_bio_handshake()    one nonblocking handshake call.
//   zn_tls_bio_write()        one nonblocking mbedtls_ssl_write.
//   zn_tls_bio_read()         one nonblocking mbedtls_ssl_read.
//   zn_tls_bio_close_notify() one nonblocking close_notify alert.
//
// The configuration (SNI, chain, names, dates, ciphersuites, trust anchor)
// is N36's. This file never sets one. Closing the stream is N33's
// (tcp_close.h): after the last call here the owner closes the identity
// through the close table. An accepted stream (N54) works the same way once
// it lives in the receive table.
//
// Locks. Every zn_tls_bio_* function runs on core 0 WITHOUT the port (lwIP)
// lock, because Mbed TLS does cryptographic work inside these calls. The
// transport callbacks take the port lock through the hooks given to init
// around each single N31 or N32 call and release it before they return to
// Mbed TLS, so no record is encrypted, decrypted or allocated while the
// lock is held. The callbacks refuse to run outside a zn_tls_bio_* call.
//
// Results. Every call returns a zn_status_t:
//
//   OK           progress: the handshake finished, *n > 0 bytes were
//                written or read, or a read reached EOF (OK with
//                *n == 0). EOF is the peer's close_notify or, after the
//                handshake, a transport EOF without one: the pinned
//                mbedtls_ssl_read returns 0 for both and MicroPython's
//                modtls reports both as EOF, so V1 does too. bio->eof
//                says which (ZN_TLS_BIO_EOF_*); a reader that must
//                detect truncation (N36, N40) checks it.
//   WOULD_BLOCK  no progress now. bio->want says which readiness to wait
//                for: ZN_TLS_BIO_WANT_READ (N31 READABLE) or
//                ZN_TLS_BIO_WANT_WRITE (N32 WRITABLE). The direction may
//                differ from the call: a read can wait to write (handshake
//                output not yet flushed), a write can wait to read (the
//                handshake is not over).
//   BUSY         another operation holds the context (see "One operation
//                at a time"), or a pending write was called with other
//                arguments. Nothing is called and bio->want is set to
//                bio->hold_want, the direction the holder waits for.
//   NO_SPACE     Mbed TLS could not allocate. Fatal. Some allocation
//                failures the pinned Mbed TLS absorbs inside the
//                handshake; the handshake then ends on the peer's fatal
//                alert, which is IO. Both fail closed.
//   CLOSED, IO, CANCELLED, STALE
//                the transport failed: N31 or N32 returned it, the peer
//                ended the stream during the handshake (CLOSED, Mbed TLS
//                CONN_EOF) or the identity was released. Fatal.
//   IO           any other Mbed TLS error (bio->tls_err keeps the code for
//                N36 to map, for example to ERR_TLS). Fatal.
//   INVALID      a NULL argument, or close_notify before the handshake
//                finished (Mbed TLS would send nothing). Changes nothing.
//
// After a fatal result every later call returns the same status at once and
// calls no Mbed TLS function, as modtls keeps last_error. The caller frees
// the context and closes the stream.
//
// Same-argument write retry. When mbedtls_ssl_write returns WANT_READ or
// WANT_WRITE it may already hold the caller's bytes as an encrypted record,
// and a later call flushes that record and reports the earlier length
// whatever it is given. So after zn_tls_bio_write returns WOULD_BLOCK the
// pending buffer pointer and length are recorded, and until a write returns
// anything else a write with another pointer or length returns BUSY without
// calling Mbed TLS. A positive result ends the pending state. The count is
// at most the record payload limit (4096 bytes in the pinned
// configuration); the caller advances by it and writes the rest. A write of
// length 0 calls Mbed TLS like any other, which may flush or run the
// handshake.
//
// One operation at a time. Mbed TLS has one output buffer per context. A
// call that returns WANT_WRITE may leave a record in it, and the next call
// of any kind flushes that record first and then acts as if its own work
// were done: mbedtls_ssl_write reports its length, and the alert path
// (close_notify, or the no_renegotiation warning a read sends for a
// HelloRequest) returns after the flush without sending the alert. So an
// operation that returns WOULD_BLOCK with ZN_TLS_BIO_WANT_WRITE, and a
// write that returns WOULD_BLOCK in either direction, holds the context in
// bio->hold. Until that operation is called again and returns something
// other than WOULD_BLOCK, every other operation except a read returns BUSY
// without calling Mbed TLS. A read waiting for input (WANT_READ) holds
// nothing: the output buffer is empty then.
//
// Reads beside a holder. Before the handshake is over a read beside a holder
// returns BUSY without calling Mbed TLS: it would run the handshake, take the
// peer's flight and build ours, which the holder would then never send. After
// the handshake a read still runs while another operation holds
// the context, so a peer that waits for us to read cannot stall the
// holder, but its send callback refuses every send (WANT_WRITE, counted in
// quiet_sends) and nothing in the output buffer moves. If the read returns
// data or EOF, that is the result. If it waits for input it returns
// WOULD_BLOCK with want READ and the holder keeps bio->hold. If it needed
// to send (the no_renegotiation warning for a HelloRequest, or handshake
// output) it returns BUSY with want restored to the holder's direction:
// call the holder first. Mbed TLS has consumed the HelloRequest by then,
// so its warning alert is never sent; the pinned Mbed TLS skips it the same
// way whenever output is pending.
//
// Directions. bio->hold_want keeps the direction the holder waits for from
// the moment it blocks until it completes or fails; it is NONE when nothing
// holds. bio->want is the direction of the last call. Every BUSY sets want
// to hold_want, so a refused call never reports a stale direction. A read
// beside a holder that waits for input sets want to READ while hold_want
// stays: the caller then waits for both and calls the holder first when
// hold_want is ready.
//
// Caller handling. On BUSY call the holder (bio->hold) next, as soon as
// bio->hold_want is ready. That readiness may already have been signalled
// and consumed by the call that got BUSY (N31 READABLE fires once), so a
// caller that only waits for a new event must instead retry the holder at
// once after BUSY; the holder then returns WOULD_BLOCK if nothing is ready.
// While nothing holds, call whatever operation the application needs.
//
// Closing. zn_tls_bio_close_notify hands exactly one close_notify alert to
// N32: a WOULD_BLOCK result is retried with the same call, which flushes
// the alert already built, and once it returned OK further calls return OK
// without calling Mbed TLS. After the first close_notify call a write
// returns CLOSED. Reads stay allowed, to see the peer's close_notify.
//
// Truncation. A transport EOF after the handshake is read as EOF with
// bio->eof ZN_TLS_BIO_EOF_TRANSPORT, not as an error, because V1 does the
// same. A body whose length the reader does not know can be cut short by
// an attacker that sends a FIN; N36 and N40 decide whether that EOF is
// acceptable.
//
// Partial records. The receive callback returns what N31 holds, up to the
// length Mbed TLS asks for; Mbed TLS keeps a partial record in its input
// buffer across WANT_READ. The send callback returns what N32 accepted;
// Mbed TLS keeps the unsent tail of the record in its output buffer and
// retries it before anything new.
//
// Transport mapping. N31 OK with bytes returns them, OK with zero bytes is
// EOF (0 to Mbed TLS), WOULD_BLOCK is WANT_READ. N32 OK returns the count,
// WOULD_BLOCK is WANT_WRITE (send buffer full or lwIP out of segments or
// pbufs: N32 armed the wake). Any other transport status is kept in
// bio->transport and Mbed TLS gets MBEDTLS_ERR_NET_CONN_RESET; the call
// then returns the transport status. The PCB is looked up with
// zn_tcp_rx_pcb on every send, so a stream that N31 lost or ended reads as
// CLOSED.
#ifndef ZENIBA_NET_TLS_BIO_H
#define ZENIBA_NET_TLS_BIO_H

#include <stddef.h>
#include <stdint.h>

#include "mbedtls/ssl.h"
#include "net_abi.h"
#include "tcp_rx.h"
#include "tcp_tx.h"

// bio->want after WOULD_BLOCK.
#define ZN_TLS_BIO_WANT_NONE  0u
#define ZN_TLS_BIO_WANT_READ  1u
#define ZN_TLS_BIO_WANT_WRITE 2u

// bio->eof: what ended the input.
#define ZN_TLS_BIO_EOF_NONE      0u
#define ZN_TLS_BIO_EOF_NOTIFY    1u // the peer's close_notify
#define ZN_TLS_BIO_EOF_TRANSPORT 2u // N31 reported EOF (FIN) first

// bio->hold: the operation that must be called again first.
#define ZN_TLS_BIO_OP_NONE      0u
#define ZN_TLS_BIO_OP_HANDSHAKE 1u
#define ZN_TLS_BIO_OP_WRITE     2u
#define ZN_TLS_BIO_OP_READ      3u
#define ZN_TLS_BIO_OP_CLOSE     4u

// The port lock. lock and unlock must not be NULL.
typedef struct {
    void (*lock)(void *ctx);
    void (*unlock)(void *ctx);
    void *ctx;
} zn_tls_bio_lock_t;

typedef struct {
    zn_tcp_rx_t *rx;
    zn_tcp_tx_t *tx;
    zn_identity_t identity;
    zn_tls_bio_lock_t lock;
    mbedtls_ssl_context *ssl;
    zn_status_t failed;     // OK until a fatal result, then that result
    zn_status_t transport;  // the first transport failure, else OK
    int tls_err;            // the Mbed TLS code of a fatal result, else 0
    uint8_t want;           // ZN_TLS_BIO_WANT_*
    uint8_t in_call;        // inside a zn_tls_bio_* call
    uint8_t locked;         // the port lock is held by a callback
    uint8_t pending;        // a write returned WOULD_BLOCK
    uint8_t eof;            // ZN_TLS_BIO_EOF_*
    uint8_t hold;           // ZN_TLS_BIO_OP_* that must finish first
    uint8_t hold_want;      // ZN_TLS_BIO_WANT_* the holder waits for, else NONE
    uint8_t closing;        // 1: close_notify started, 2: alert handed to N32
    uint8_t quiet;          // a read runs while another operation holds: no send
    uint32_t quiet_sends;   // sends refused inside such a read
    const void *pending_buf;
    size_t pending_len;
    // Counts.
    uint32_t bytes_in, bytes_out;     // transport bytes (wrap)
    uint32_t short_reads;             // reads that returned fewer bytes than asked
    uint32_t short_writes;            // sends N32 accepted in part
    uint32_t read_blocks, write_blocks; // WANT_READ and WANT_WRITE from the transport
    uint32_t refused;                 // callbacks outside a call, BUSY writes
} zn_tls_bio_t;

// Names the stream and installs the callbacks on ssl with
// mbedtls_ssl_set_bio. rx and tx must outlive bio. INVALID for a NULL
// argument or lock hook.
zn_status_t zn_tls_bio_init(zn_tls_bio_t *bio, mbedtls_ssl_context *ssl, zn_tcp_rx_t *rx,
                            zn_tcp_tx_t *tx, const zn_identity_t *id,
                            const zn_tls_bio_lock_t *lock);

// mbedtls_ssl_handshake. OK when the handshake is over.
zn_status_t zn_tls_bio_handshake(zn_tls_bio_t *bio);

// mbedtls_ssl_write of up to len bytes from buf. *written gets the count on
// OK, else 0. See "Same-argument write retry".
zn_status_t zn_tls_bio_write(zn_tls_bio_t *bio, const void *buf, size_t len, size_t *written);

// mbedtls_ssl_read of up to len bytes into buf. OK with *n > 0: bytes; OK
// with *n == 0: EOF (bio->eof set) or len 0.
zn_status_t zn_tls_bio_read(zn_tls_bio_t *bio, void *buf, size_t len, size_t *n);

// mbedtls_ssl_close_notify. OK once the alert was handed to N32.
zn_status_t zn_tls_bio_close_notify(zn_tls_bio_t *bio);

// The transport callbacks, public for tests. ctx is the zn_tls_bio_t.
int zn_tls_bio_send(void *ctx, const unsigned char *buf, size_t len);
int zn_tls_bio_recv(void *ctx, unsigned char *buf, size_t len);

#endif // ZENIBA_NET_TLS_BIO_H
