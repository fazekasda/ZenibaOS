// SPDX-License-Identifier: Apache-2.0
//
// Verified TLS client over the nonblocking transport (plan row N36).
// Internal to firmware/net: no guest code and no Rust code includes it, and
// nothing here is part of the ABI in net_abi.h.
//
// One zn_tls_client_t per outbound TLS stream. It owns the Mbed TLS
// configuration, context and trust chain, and drives them through N35
// (tls_bio.h) on a stream that N31 owns and N32 writes:
//
//   zn_tls_client_start()        checks the clock and the anchor, parses
//                                the anchor, configures the context and
//                                joins it to the stream. Sends nothing.
//   zn_tls_client_handshake()    one nonblocking handshake step.
//   zn_tls_client_write()        one nonblocking write, only after a
//   zn_tls_client_read()         verified handshake; likewise read and
//   zn_tls_client_close_notify() close_notify.
//   zn_tls_client_free()         frees everything; safe to repeat.
//
// Verification. The configuration replaces V1's
// SSLContext(PROTOCOL_TLS_CLIENT) with verify_mode CERT_REQUIRED,
// load_verify_locations(ca) and wrap_socket(server_hostname=host):
//
//   authmode       MBEDTLS_SSL_VERIFY_REQUIRED. The handshake fails on any
//                  verification flag. Nothing turns it off.
//   trust          the N34 anchor only (zt_anchor_t), parsed with
//                  mbedtls_x509_crt_parse over zt_parse_len() bytes, as
//                  modtls does. Any nonzero parse result, or a chain with
//                  no certificate, fails closed.
//   name and SNI   mbedtls_ssl_set_hostname(host): the server_name
//                  extension and the name checked against the leaf's
//                  subjectAltName (or CN without SAN), as the pinned
//                  Mbed TLS implements it. host must be non-empty.
//   dates          the pinned Mbed TLS checks notBefore and notAfter of
//                  every certificate in the chain against the platform
//                  clock (rp2_rtctime_seconds on the badge).
//   versions       TLS 1.2 minimum. The pinned configuration has no 1.3.
//
// After the handshake reports success the client checks again that
// mbedtls_ssl_get_verify_result() is 0. That check alone does not prove a
// verified chain: a new session starts at 0xFFFFFFFF, but the pinned Mbed
// TLS sets 0 without any certificate when the suite uses none (the PSK key
// exchanges, which the shared configuration enables). What keeps those
// suites out is that the client configures no PSK: Mbed TLS then leaves PSK
// suites out of the ClientHello (mbedtls_ssl_validate_ciphersuite) and
// refuses a ServerHello that picks a suite it did not offer. So every
// negotiable suite has a server certificate, and with VERIFY_REQUIRED a 0
// means that chain was verified. Never add mbedtls_ssl_conf_psk here. (The
// pinned configuration does not keep the peer certificate, so
// mbedtls_ssl_get_peer_cert() is NULL and cannot serve as the check.)
//
// Fail closed, no fallback. Write, read and close_notify return INVALID
// and call nothing until the verified handshake finished, so no request
// byte reaches N32 before verification. A failed start or handshake is
// sticky: the client never retries without TLS and never with weaker
// settings. The caller frees the client and closes the stream through N33.
//
// Result codes. On failure c->code holds V1's terminal code:
//
//   ZN_TLS_ERR_CLOCK       check_clock and utc_year < ZT_MIN_UTC_YEAR
//                          (zt_clock_check). Checked first; nothing else
//                          runs.
//   ZN_TLS_ERR_TLS         the anchor is not ZT_OK (zt_current), does not
//                          parse, or holds no certificate; Mbed TLS setup
//                          failed; any handshake failure that is not a
//                          certificate verification failure, including
//                          transport failures during the handshake (V1
//                          classify: phase HANDSHAKE).
//   ZN_TLS_ERR_CERT_NAME   verification failed with BADCERT_CN_MISMATCH.
//   ZN_TLS_ERR_CERT_TIME   otherwise with BADCERT_EXPIRED or
//                          BADCERT_FUTURE.
//   ZN_TLS_ERR_CERT_CHAIN  any other verification failure.
//
// The order name, time, chain is V1's (zeniba_net_device.Port.classify
// tests the verify_info text in that order; a differential over every
// combination of the non-CRL flags matches it. V1 also reads "The CRL is
// expired" as a time failure; the pinned configuration has no CRL parser
// and the client passes no CRL, so CRL flags never occur).
// c->verify_flags keeps the Mbed TLS flags. After the handshake the client
// sets no code; N40 maps a failed write or read (V1: ERR_TLS while the
// request is being written, ERR_IO after).
//
// Clock semantics. V1 checks the clock once when a transfer starts, only if
// the transfer asked for it (check_clock), and reports ERR_CLOCK with no
// socket. N40 keeps that check at transfer start; start() repeats it with
// the same flag so a client can never be started on an unset clock that
// the caller meant to refuse. check_clock false never disables certificate
// validation: Mbed TLS still checks the dates against the clock, so on an
// unset clock (2021 after a hard reset) a valid certificate is "future"
// and the handshake ends as ZN_TLS_ERR_CERT_TIME, as V1 does
// (zeniba_net_cases clock-unset-tls).
//
// Locks. Every function runs on core 0 WITHOUT the port lock: start parses
// certificates and allocates, the handshake verifies signatures. N35 takes
// the lock only around each transport call.
//
// Holder and directions. Results are N35's, passed through unchanged:
// WOULD_BLOCK with bio.want, BUSY with bio.hold and bio.hold_want. On BUSY
// call the holder at once (N35 "Caller handling"). Before the handshake
// finished only the handshake may run, so it can never see BUSY.
//
// EOF. A read that returns OK with *n == 0 is EOF. zn_tls_client_eof()
// says whether it was the peer's close_notify (ZN_TLS_BIO_EOF_NOTIFY) or a
// transport FIN without one (ZN_TLS_BIO_EOF_TRANSPORT), which may be a
// truncation. N40 decides whether that is acceptable for the body framing.
#ifndef ZENIBA_NET_TLS_CLIENT_H
#define ZENIBA_NET_TLS_CLIENT_H

#include <stddef.h>
#include <stdint.h>

#include "mbedtls/ssl.h"
#include "mbedtls/x509_crt.h"
#include "net_abi.h"
#include "tls_bio.h"
#include "trust.h"

// V1 zeniba_net terminal codes the client can produce.
#define ZN_TLS_OK             0
#define ZN_TLS_ERR_CLOCK      1
#define ZN_TLS_ERR_CERT_CHAIN 5
#define ZN_TLS_ERR_CERT_NAME  6
#define ZN_TLS_ERR_CERT_TIME  7
#define ZN_TLS_ERR_TLS        8

// c->state.
#define ZN_TLS_CLIENT_NONE      0u // not started or freed
#define ZN_TLS_CLIENT_HANDSHAKE 1u // started, handshake not finished
#define ZN_TLS_CLIENT_READY     2u // verified handshake finished
#define ZN_TLS_CLIENT_FAILED    3u // start or handshake failed; see code

typedef struct {
    const zt_anchor_t *anchor; // the N34 anchor; must be ZT_OK in zt_current
    const char *host;          // SNI and the name to verify; non-empty
    int check_clock;           // V1 Transfer.check_clock
    int utc_year;              // read right before start
    int (*f_rng)(void *, unsigned char *, size_t);
    void *p_rng;
    zn_tcp_rx_t *rx;
    zn_tcp_tx_t *tx;
    const zn_identity_t *id;
    const zn_tls_bio_lock_t *lock;
} zn_tls_client_params_t;

typedef struct {
    mbedtls_ssl_config conf;
    mbedtls_ssl_context ssl;
    mbedtls_x509_crt ca;
    zn_tls_bio_t bio;
    uint8_t live;          // conf, ssl and ca are initialised
    uint8_t state;         // ZN_TLS_CLIENT_*
    uint8_t code;          // ZN_TLS_OK or ZN_TLS_ERR_*
    zn_status_t status;    // the failing status, else OK
    int tls_err;           // the Mbed TLS code of the failure, else 0
    uint32_t verify_flags; // mbedtls_ssl_get_verify_result after a failure
    uint32_t steps;        // handshake calls
} zn_tls_client_t;

// OK: started, call zn_tls_client_handshake. INVALID: a NULL or empty
// argument; nothing is allocated and state stays NONE. Otherwise the
// client failed closed (state FAILED, code set): IO for a refused clock or
// anchor or a setup error, NO_SPACE when Mbed TLS could not allocate.
// Any earlier content of c is overwritten: free it first.
zn_status_t zn_tls_client_start(zn_tls_client_t *c, const zn_tls_client_params_t *p);

// OK once the handshake finished and verification passed. WOULD_BLOCK and
// BUSY as N35. Any other result is fatal and sticky with code set.
zn_status_t zn_tls_client_handshake(zn_tls_client_t *c);

// N35 write, read and close_notify. INVALID before the client is READY.
zn_status_t zn_tls_client_write(zn_tls_client_t *c, const void *buf, size_t len, size_t *written);
zn_status_t zn_tls_client_read(zn_tls_client_t *c, void *buf, size_t len, size_t *n);
zn_status_t zn_tls_client_close_notify(zn_tls_client_t *c);

// ZN_TLS_BIO_EOF_* of the last read.
uint8_t zn_tls_client_eof(const zn_tls_client_t *c);

// Frees the context, configuration and chain. Safe on a client that was
// never started, failed or was already freed.
void zn_tls_client_free(zn_tls_client_t *c);

#endif // ZENIBA_NET_TLS_CLIENT_H
