// SPDX-License-Identifier: Apache-2.0
//
// Verified TLS client over the nonblocking transport (plan row N36). See
// tls_client.h.
#include "tls_client.h"

#include <string.h>

#include "mbedtls/error.h"
#include "mbedtls/x509.h"

static zn_status_t fail(zn_tls_client_t *c, zn_status_t st, uint8_t code, int tls_err) {
    c->state = ZN_TLS_CLIENT_FAILED;
    c->status = st;
    c->code = code;
    c->tls_err = tls_err;
    return st;
}

static zn_status_t setup_failed(zn_tls_client_t *c, int ret) {
    zn_status_t st = (ret == MBEDTLS_ERR_SSL_ALLOC_FAILED || ret == MBEDTLS_ERR_X509_ALLOC_FAILED ||
                      ret == MBEDTLS_ERR_MPI_ALLOC_FAILED || ret == MBEDTLS_ERR_PK_ALLOC_FAILED ||
                      ret == MBEDTLS_ERR_ASN1_ALLOC_FAILED)
                         ? ZN_STATUS_NO_SPACE
                         : ZN_STATUS_IO;
    return fail(c, st, ZN_TLS_ERR_TLS, ret);
}

// V1 Port.classify: name, then time, then chain.
static uint8_t cert_code(uint32_t flags) {
    if (flags & MBEDTLS_X509_BADCERT_CN_MISMATCH)
        return ZN_TLS_ERR_CERT_NAME;
    if (flags & (MBEDTLS_X509_BADCERT_EXPIRED | MBEDTLS_X509_BADCERT_FUTURE))
        return ZN_TLS_ERR_CERT_TIME;
    return ZN_TLS_ERR_CERT_CHAIN;
}

zn_status_t zn_tls_client_start(zn_tls_client_t *c, const zn_tls_client_params_t *p) {
    if (c == NULL)
        return ZN_STATUS_INVALID;
    memset(c, 0, sizeof *c);
    if (p == NULL || p->anchor == NULL || p->host == NULL || p->host[0] == '\0' ||
        p->f_rng == NULL || p->rx == NULL || p->tx == NULL || p->id == NULL || p->lock == NULL)
        return ZN_STATUS_INVALID;

    // V1 _step NEW: the clock first, before anything else.
    if (p->check_clock && zt_clock_check(p->utc_year) != ZT_OK)
        return fail(c, ZN_STATUS_IO, ZN_TLS_ERR_CLOCK, 0);

    mbedtls_ssl_config_init(&c->conf);
    mbedtls_ssl_init(&c->ssl);
    mbedtls_x509_crt_init(&c->ca);
    c->live = 1;

    // The anchor: loaded under the current mount generation, then parsed
    // by Mbed TLS. zt_der_shape alone is not validation (trust.h).
    if (zt_current(p->anchor) != ZT_OK)
        return fail(c, ZN_STATUS_IO, ZN_TLS_ERR_TLS, 0);
    // modtls: any nonzero result, including a PEM bundle in which only some
    // certificates parsed (a positive count), refuses the anchor.
    int ret = mbedtls_x509_crt_parse(&c->ca, p->anchor->der, zt_parse_len(p->anchor));
    if (ret != 0)
        return setup_failed(c, ret > 0 ? MBEDTLS_ERR_X509_INVALID_FORMAT : ret);
    if (c->ca.version == 0 || c->ca.raw.len == 0)
        return fail(c, ZN_STATUS_IO, ZN_TLS_ERR_TLS, 0);

    ret = mbedtls_ssl_config_defaults(&c->conf, MBEDTLS_SSL_IS_CLIENT,
                                      MBEDTLS_SSL_TRANSPORT_STREAM, MBEDTLS_SSL_PRESET_DEFAULT);
    if (ret != 0)
        return setup_failed(c, ret);
    mbedtls_ssl_conf_authmode(&c->conf, MBEDTLS_SSL_VERIFY_REQUIRED);
    mbedtls_ssl_conf_ca_chain(&c->conf, &c->ca, NULL);
    mbedtls_ssl_conf_rng(&c->conf, p->f_rng, p->p_rng);
    mbedtls_ssl_conf_min_tls_version(&c->conf, MBEDTLS_SSL_VERSION_TLS1_2);

    ret = mbedtls_ssl_setup(&c->ssl, &c->conf);
    if (ret != 0)
        return setup_failed(c, ret);
    ret = mbedtls_ssl_set_hostname(&c->ssl, p->host);
    if (ret != 0)
        return setup_failed(c, ret);

    zn_status_t st = zn_tls_bio_init(&c->bio, &c->ssl, p->rx, p->tx, p->id, p->lock);
    if (st != ZN_STATUS_OK)
        return fail(c, st, ZN_TLS_ERR_TLS, 0);
    c->state = ZN_TLS_CLIENT_HANDSHAKE;
    return ZN_STATUS_OK;
}

zn_status_t zn_tls_client_handshake(zn_tls_client_t *c) {
    if (c == NULL)
        return ZN_STATUS_INVALID;
    if (c->state == ZN_TLS_CLIENT_READY)
        return ZN_STATUS_OK;
    if (c->state == ZN_TLS_CLIENT_FAILED)
        return c->status;
    if (c->state != ZN_TLS_CLIENT_HANDSHAKE)
        return ZN_STATUS_INVALID;
    c->steps++;
    zn_status_t st = zn_tls_bio_handshake(&c->bio);
    if (st == ZN_STATUS_WOULD_BLOCK || st == ZN_STATUS_BUSY)
        return st;
    if (st == ZN_STATUS_OK) {
        uint32_t flags = mbedtls_ssl_get_verify_result(&c->ssl);
        // A backstop, not the proof: a suite without a server certificate
        // (PSK) also leaves 0. No PSK is configured, so no such suite can
        // be negotiated; see "Verification" in tls_client.h.
        if (flags != 0) {
            c->verify_flags = flags;
            return fail(c, ZN_STATUS_IO, cert_code(flags), MBEDTLS_ERR_X509_CERT_VERIFY_FAILED);
        }
        c->state = ZN_TLS_CLIENT_READY;
        return ZN_STATUS_OK;
    }
    if (c->bio.tls_err == MBEDTLS_ERR_X509_CERT_VERIFY_FAILED) {
        c->verify_flags = mbedtls_ssl_get_verify_result(&c->ssl);
        return fail(c, st, cert_code(c->verify_flags), c->bio.tls_err);
    }
    return fail(c, st, ZN_TLS_ERR_TLS, c->bio.tls_err);
}

zn_status_t zn_tls_client_write(zn_tls_client_t *c, const void *buf, size_t len, size_t *written) {
    if (written != NULL)
        *written = 0;
    if (c == NULL || c->state != ZN_TLS_CLIENT_READY)
        return ZN_STATUS_INVALID;
    return zn_tls_bio_write(&c->bio, buf, len, written);
}

zn_status_t zn_tls_client_read(zn_tls_client_t *c, void *buf, size_t len, size_t *n) {
    if (n != NULL)
        *n = 0;
    if (c == NULL || c->state != ZN_TLS_CLIENT_READY)
        return ZN_STATUS_INVALID;
    return zn_tls_bio_read(&c->bio, buf, len, n);
}

zn_status_t zn_tls_client_close_notify(zn_tls_client_t *c) {
    if (c == NULL || c->state != ZN_TLS_CLIENT_READY)
        return ZN_STATUS_INVALID;
    return zn_tls_bio_close_notify(&c->bio);
}

uint8_t zn_tls_client_eof(const zn_tls_client_t *c) {
    return c == NULL ? ZN_TLS_BIO_EOF_NONE : c->bio.eof;
}

void zn_tls_client_free(zn_tls_client_t *c) {
    if (c == NULL)
        return;
    if (c->live) {
        mbedtls_ssl_free(&c->ssl);
        mbedtls_ssl_config_free(&c->conf);
        mbedtls_x509_crt_free(&c->ca);
    }
    memset(c, 0, sizeof *c);
}
