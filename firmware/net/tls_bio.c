// SPDX-License-Identifier: Apache-2.0
//
// Nonblocking Mbed TLS transport over a raw lwIP TCP stream (plan row N35).
// See tls_bio.h for the contract.
#include "tls_bio.h"

#include <string.h>

#include "mbedtls/asn1.h"
#include "mbedtls/bignum.h"
#include "mbedtls/cipher.h"
#include "mbedtls/ecp.h"
#include "mbedtls/md.h"
#include "mbedtls/net_sockets.h"
#include "mbedtls/pem.h"
#include "mbedtls/pk.h"
#include "mbedtls/x509.h"

// The pinned Mbed TLS codes that mean an allocation failed. A code may
// combine a high-level part (bits 7 to 15) with a low-level part (bits 0 to
// 6); either part counts.
static const int alloc_codes[] = {
    MBEDTLS_ERR_SSL_ALLOC_FAILED, MBEDTLS_ERR_CIPHER_ALLOC_FAILED, MBEDTLS_ERR_MD_ALLOC_FAILED,
    MBEDTLS_ERR_PK_ALLOC_FAILED,  MBEDTLS_ERR_ECP_ALLOC_FAILED,    MBEDTLS_ERR_X509_ALLOC_FAILED,
    MBEDTLS_ERR_PEM_ALLOC_FAILED, MBEDTLS_ERR_MPI_ALLOC_FAILED,    MBEDTLS_ERR_ASN1_ALLOC_FAILED,
};

static int is_alloc_failure(int ret) {
    int code = -ret;
    int high = -(code & 0xff80);
    int low = -(code & 0x007f);
    for (size_t i = 0; i < sizeof alloc_codes / sizeof alloc_codes[0]; i++) {
        if ((high != 0 && high == alloc_codes[i]) || (low != 0 && low == alloc_codes[i]))
            return 1;
    }
    return 0;
}

zn_status_t zn_tls_bio_init(zn_tls_bio_t *bio, mbedtls_ssl_context *ssl, zn_tcp_rx_t *rx,
                            zn_tcp_tx_t *tx, const zn_identity_t *id,
                            const zn_tls_bio_lock_t *lock) {
    if (bio == NULL || ssl == NULL || rx == NULL || tx == NULL || id == NULL || lock == NULL ||
        lock->lock == NULL || lock->unlock == NULL)
        return ZN_STATUS_INVALID;
    memset(bio, 0, sizeof *bio);
    bio->rx = rx;
    bio->tx = tx;
    bio->identity = *id;
    bio->lock = *lock;
    bio->ssl = ssl;
    bio->failed = ZN_STATUS_OK;
    bio->transport = ZN_STATUS_OK;
    mbedtls_ssl_set_bio(ssl, bio, zn_tls_bio_send, zn_tls_bio_recv, NULL);
    return ZN_STATUS_OK;
}

// Records a transport failure; only the first is kept.
static int transport_failed(zn_tls_bio_t *bio, zn_status_t st) {
    if (bio->transport == ZN_STATUS_OK)
        bio->transport = st;
    return MBEDTLS_ERR_NET_CONN_RESET;
}

int zn_tls_bio_send(void *ctx, const unsigned char *buf, size_t len) {
    zn_tls_bio_t *bio = ctx;
    if (bio == NULL || !bio->in_call || bio->locked) {
        if (bio != NULL)
            bio->refused++;
        return MBEDTLS_ERR_SSL_INTERNAL_ERROR;
    }
    if (bio->quiet) {
        // A read beside a held operation must not flush or add output.
        bio->quiet_sends++;
        return MBEDTLS_ERR_SSL_WANT_WRITE;
    }
    if (bio->transport != ZN_STATUS_OK)
        return MBEDTLS_ERR_NET_CONN_RESET;
    // N32 takes at most 0xffff bytes per call anyway.
    uint32_t ask = len > 0xffffu ? 0xffffu : (uint32_t)len;
    uint32_t written = 0;
    bio->lock.lock(bio->lock.ctx);
    bio->locked = 1;
    zn_status_t st;
    struct tcp_pcb *pcb = zn_tcp_rx_pcb(bio->rx, &bio->identity);
    if (pcb == NULL) {
        zn_tcp_rx_info_t info;
        st = zn_tcp_rx_info(bio->rx, &bio->identity, &info);
        if (st == ZN_STATUS_OK)
            st = info.status != ZN_STATUS_OK ? info.status : ZN_STATUS_CLOSED;
    } else {
        st = zn_tcp_tx_write(bio->tx, pcb, buf, ask, &written);
    }
    bio->locked = 0;
    bio->lock.unlock(bio->lock.ctx);

    if (st == ZN_STATUS_WOULD_BLOCK) {
        bio->write_blocks++;
        return MBEDTLS_ERR_SSL_WANT_WRITE;
    }
    if (st != ZN_STATUS_OK)
        return transport_failed(bio, st);
    if (written == 0 && len > 0) {
        // N32 gives WOULD_BLOCK rather than OK with nothing; be safe.
        bio->write_blocks++;
        return MBEDTLS_ERR_SSL_WANT_WRITE;
    }
    if (written < len)
        bio->short_writes++;
    bio->bytes_out += written;
    return (int)written;
}

int zn_tls_bio_recv(void *ctx, unsigned char *buf, size_t len) {
    zn_tls_bio_t *bio = ctx;
    if (bio == NULL || !bio->in_call || bio->locked) {
        if (bio != NULL)
            bio->refused++;
        return MBEDTLS_ERR_SSL_INTERNAL_ERROR;
    }
    if (bio->transport != ZN_STATUS_OK)
        return MBEDTLS_ERR_NET_CONN_RESET;
    // Mbed TLS returns the count as int.
    size_t ask = len > 0x7fffffffu ? 0x7fffffffu : len;
    size_t n = 0;
    bio->lock.lock(bio->lock.ctx);
    bio->locked = 1;
    zn_status_t st = zn_tcp_rx_read(bio->rx, &bio->identity, buf, ask, &n);
    bio->locked = 0;
    bio->lock.unlock(bio->lock.ctx);

    if (st == ZN_STATUS_WOULD_BLOCK) {
        bio->read_blocks++;
        return MBEDTLS_ERR_SSL_WANT_READ;
    }
    if (st != ZN_STATUS_OK)
        return transport_failed(bio, st);
    if (n < ask)
        bio->short_reads++;
    bio->bytes_in += (uint32_t)n;
    if (n == 0 && ask > 0 && bio->eof == ZN_TLS_BIO_EOF_NONE)
        bio->eof = ZN_TLS_BIO_EOF_TRANSPORT;
    return (int)n; // 0 is EOF: CONN_EOF in the handshake, 0 from a read
}

// Maps an Mbed TLS result below zero. WANT codes set bio->want; anything
// else is fatal and kept.
static zn_status_t map_error(zn_tls_bio_t *bio, int ret) {
    if (ret == MBEDTLS_ERR_SSL_WANT_READ) {
        bio->want = ZN_TLS_BIO_WANT_READ;
        return ZN_STATUS_WOULD_BLOCK;
    }
    if (ret == MBEDTLS_ERR_SSL_WANT_WRITE) {
        bio->want = ZN_TLS_BIO_WANT_WRITE;
        return ZN_STATUS_WOULD_BLOCK;
    }
    zn_status_t st;
    if (bio->transport != ZN_STATUS_OK)
        st = bio->transport;
    else if (is_alloc_failure(ret))
        st = ZN_STATUS_NO_SPACE;
    else if (ret == MBEDTLS_ERR_SSL_CONN_EOF)
        st = ZN_STATUS_CLOSED;
    else
        st = ZN_STATUS_IO;
    bio->tls_err = ret;
    bio->failed = st;
    bio->pending = 0;
    bio->pending_buf = NULL;
    bio->pending_len = 0;
    bio->hold = ZN_TLS_BIO_OP_NONE;
    bio->hold_want = ZN_TLS_BIO_WANT_NONE;
    return st;
}


// Starts a call of operation op: the kept fatal status, BUSY while another
// operation holds the context, else OK. BUSY sets want to the
// holder's direction.
static zn_status_t enter(zn_tls_bio_t *bio, uint8_t op) {
    if (bio->failed != ZN_STATUS_OK)
        return bio->failed;
    if (bio->hold != ZN_TLS_BIO_OP_NONE && bio->hold != op) {
        bio->refused++;
        bio->want = bio->hold_want;
        return ZN_STATUS_BUSY;
    }
    bio->want = ZN_TLS_BIO_WANT_NONE;
    bio->in_call = 1;
    return ZN_STATUS_OK;
}

// Ends a call of op with Mbed TLS result ret (below zero). An operation
// holds the context while Mbed TLS may keep output it has not flushed
// (WANT_WRITE), and a write holds it on any WANT (its record may be built).
static zn_status_t leave_error(zn_tls_bio_t *bio, uint8_t op, int ret) {
    zn_status_t st = map_error(bio, ret);
    if (st == ZN_STATUS_WOULD_BLOCK)
        bio->hold = (op == ZN_TLS_BIO_OP_WRITE || bio->want == ZN_TLS_BIO_WANT_WRITE)
                        ? op
                        : ZN_TLS_BIO_OP_NONE;
    if (st == ZN_STATUS_WOULD_BLOCK)
        bio->hold_want = bio->hold != ZN_TLS_BIO_OP_NONE ? bio->want : ZN_TLS_BIO_WANT_NONE;
    return st;
}

zn_status_t zn_tls_bio_handshake(zn_tls_bio_t *bio) {
    if (bio == NULL)
        return ZN_STATUS_INVALID;
    zn_status_t st = enter(bio, ZN_TLS_BIO_OP_HANDSHAKE);
    if (st != ZN_STATUS_OK)
        return st;
    int ret = mbedtls_ssl_handshake(bio->ssl);
    bio->in_call = 0;
    if (ret == 0) {
        bio->hold = ZN_TLS_BIO_OP_NONE;
        bio->hold_want = ZN_TLS_BIO_WANT_NONE;
        return ZN_STATUS_OK;
    }
    return leave_error(bio, ZN_TLS_BIO_OP_HANDSHAKE, ret);
}

zn_status_t zn_tls_bio_write(zn_tls_bio_t *bio, const void *buf, size_t len, size_t *written) {
    if (written != NULL)
        *written = 0;
    if (bio == NULL || written == NULL || (buf == NULL && len > 0))
        return ZN_STATUS_INVALID;
    if (bio->failed != ZN_STATUS_OK)
        return bio->failed;
    if (bio->closing)
        return ZN_STATUS_CLOSED;
    if (bio->pending && (buf != bio->pending_buf || len != bio->pending_len)) {
        bio->refused++;
        bio->want = bio->hold_want;
        return ZN_STATUS_BUSY;
    }
    zn_status_t st = enter(bio, ZN_TLS_BIO_OP_WRITE);
    if (st != ZN_STATUS_OK)
        return st;
    int ret = mbedtls_ssl_write(bio->ssl, buf, len);
    bio->in_call = 0;
    if (ret >= 0) {
        bio->pending = 0;
        bio->pending_buf = NULL;
        bio->pending_len = 0;
        bio->hold = ZN_TLS_BIO_OP_NONE;
        bio->hold_want = ZN_TLS_BIO_WANT_NONE;
        *written = (size_t)ret;
        return ZN_STATUS_OK;
    }
    st = leave_error(bio, ZN_TLS_BIO_OP_WRITE, ret);
    if (st == ZN_STATUS_WOULD_BLOCK) {
        bio->pending = 1;
        bio->pending_buf = buf;
        bio->pending_len = len;
    }
    return st;
}

zn_status_t zn_tls_bio_read(zn_tls_bio_t *bio, void *buf, size_t len, size_t *n) {
    if (n != NULL)
        *n = 0;
    if (bio == NULL || n == NULL || (buf == NULL && len > 0))
        return ZN_STATUS_INVALID;
    if (bio->failed != ZN_STATUS_OK)
        return bio->failed;
    // Another operation holds the context: read anyway, so a peer that waits
    // for us to read cannot deadlock the holder, but refuse every send.
    uint8_t other = bio->hold != ZN_TLS_BIO_OP_NONE && bio->hold != ZN_TLS_BIO_OP_READ;
    if (other && !mbedtls_ssl_is_handshake_over(bio->ssl)) {
        // A read would run the handshake: it would consume the peer's flight
        // and build ours, which the holder then never sends. Leave the input
        // to the holder.
        bio->want = bio->hold_want;
        bio->refused++;
        return ZN_STATUS_BUSY;
    }
    bio->in_call = 1;
    bio->want = ZN_TLS_BIO_WANT_NONE;
    bio->quiet = other;
    int ret = mbedtls_ssl_read(bio->ssl, buf, len);
    bio->quiet = 0;
    bio->in_call = 0;
    if (ret >= 0 || ret == MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY) {
        if (!other) {
            bio->hold = ZN_TLS_BIO_OP_NONE;
            bio->hold_want = ZN_TLS_BIO_WANT_NONE;
        }
        bio->want = other ? bio->hold_want : ZN_TLS_BIO_WANT_NONE;
        if (ret >= 0) {
            *n = (size_t)ret;
            return ZN_STATUS_OK;
        }
        if (bio->eof == ZN_TLS_BIO_EOF_NONE)
            bio->eof = ZN_TLS_BIO_EOF_NOTIFY;
        return ZN_STATUS_OK; // EOF, as modtls
    }
    if (other && (ret == MBEDTLS_ERR_SSL_WANT_READ || ret == MBEDTLS_ERR_SSL_WANT_WRITE)) {
        if (ret == MBEDTLS_ERR_SSL_WANT_READ) {
            bio->want = ZN_TLS_BIO_WANT_READ;
            return ZN_STATUS_WOULD_BLOCK; // the holder keeps the context
        }
        // The read needs to send: the holder must finish first.
        bio->want = bio->hold_want;
        bio->refused++;
        return ZN_STATUS_BUSY;
    }
    return leave_error(bio, ZN_TLS_BIO_OP_READ, ret);
}

zn_status_t zn_tls_bio_close_notify(zn_tls_bio_t *bio) {
    if (bio == NULL)
        return ZN_STATUS_INVALID;
    if (bio->failed != ZN_STATUS_OK)
        return bio->failed;
    if (bio->closing == 2)
        return ZN_STATUS_OK; // the alert was handed over once already
    if (bio->hold == ZN_TLS_BIO_OP_NONE && !mbedtls_ssl_is_handshake_over(bio->ssl))
        return ZN_STATUS_INVALID; // Mbed TLS would send nothing and return 0
    zn_status_t st = enter(bio, ZN_TLS_BIO_OP_CLOSE);
    if (st != ZN_STATUS_OK)
        return st;
    bio->closing = 1;
    int ret = mbedtls_ssl_close_notify(bio->ssl);
    bio->in_call = 0;
    if (ret == 0) {
        bio->hold = ZN_TLS_BIO_OP_NONE;
        bio->hold_want = ZN_TLS_BIO_WANT_NONE;
        bio->closing = 2;
        return ZN_STATUS_OK;
    }
    return leave_error(bio, ZN_TLS_BIO_OP_CLOSE, ret);
}
