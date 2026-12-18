/* N36: host tests for firmware/net/tls_client.c, the verified TLS client,
 * over the pinned Mbed TLS with MicroPython's rp2 configuration unchanged,
 * N35 (tls_bio.c) and the N30 to N33 stream files on the pinned raw lwIP
 * core. The lwIP fakes, the counted port lock and the wrapped transport and
 * record cipher calls are N35's harness (test_tls_bio.c).
 *
 * The peer is a TLS server on a listener of the same stack with a real
 * certificate: gen.sh makes the fixtures with OpenSSL at test time (fresh
 * P-256 keys, names under .test, fixed dates), so nothing is committed or
 * secret. The client gets the anchor as N34 leaves it (bytes, form, mount
 * generation); zt_current, zt_parse_len, zt_clock_check, zt_form_of and
 * zt_der_shape are the real trust.c functions, cut out by run.sh, over a
 * stand-in mount generation.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>"; the run ends
 * with "tls client host tests: ok".
 */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "lwip/init.h"
#include "lwip/ip4.h"
#include "lwip/mem.h"
#include "lwip/memp.h"
#include "lwip/netif.h"
#include "lwip/pbuf.h"
#include "lwip/priv/tcp_priv.h"
#include "lwip/tcp.h"
#include "lwip/timeouts.h"

#include "mbedtls/cipher.h"
#include "mbedtls/ctr_drbg.h"
#include "mbedtls/entropy.h"
#include "mbedtls/net_sockets.h"
#include "mbedtls/platform_time.h"
#include "mbedtls/ssl.h"

#include "tcp_close.h"
#include "tcp_connect.h"
#include "tcp_rx.h"
#include "tcp_tx.h"
#include "tls_bio.h"

static int failures;
static const char *current;

#define CHECK(cond)                                                          \
    do {                                                                     \
        if (!(cond)) {                                                       \
            printf("FAIL %s: %s (line %d)\n", current, #cond, __LINE__);     \
            failures++;                                                      \
            return;                                                          \
        }                                                                    \
    } while (0)

/* ---- lwIP fakes --------------------------------------------------------- */

static uint32_t rand_state = 1;
unsigned int harness_rand(void) {
    rand_state = rand_state * 1103515245u + 12345u;
    return rand_state >> 8;
}

#define CLOCK_START 0xfffff000u
static uint32_t now_ms = CLOCK_START;
u32_t sys_now(void) { return now_ms; }

void *__real_mem_malloc(mem_size_t size);
void __real_mem_free(void *mem);
void *__real_memp_malloc(memp_t type);
void __real_memp_free(memp_t type, void *mem);

static uint32_t lwip_calls, lwip_fail_at;
static int32_t live_heap, live_pool, live_tcp;

static bool lwip_fails(void) {
    lwip_calls++;
    return lwip_fail_at != 0 && lwip_calls == lwip_fail_at;
}

void *__wrap_mem_malloc(mem_size_t size) {
    if (lwip_fails())
        return NULL;
    void *p = __real_mem_malloc(size);
    if (p != NULL)
        live_heap++;
    return p;
}

void __wrap_mem_free(void *mem) {
    if (mem != NULL)
        live_heap--;
    __real_mem_free(mem);
}

void *__wrap_memp_malloc(memp_t type) {
    if (type != MEMP_SYS_TIMEOUT && lwip_fails())
        return NULL;
    void *p = __real_memp_malloc(type);
    if (p != NULL && type != MEMP_SYS_TIMEOUT)
        live_pool++;
    if (p != NULL && type == MEMP_TCP_PCB)
        live_tcp++;
    return p;
}

void __wrap_memp_free(memp_t type, void *mem) {
    if (mem != NULL && type != MEMP_SYS_TIMEOUT)
        live_pool--;
    if (mem != NULL && type == MEMP_TCP_PCB)
        live_tcp--;
    __real_memp_free(type, mem);
}

#define WIRE_SLOTS 128
#define FRAME_MAX 1600
struct frame {
    uint16_t len;
    uint8_t data[FRAME_MAX];
};
static struct netif nif;
static struct frame wire[WIRE_SLOTS];
static unsigned wire_head, wire_count;
static unsigned split_first, split_piece; /* 0: one pbuf per frame */

static err_t fake_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)n;
    (void)dst;
    if (wire_count == WIRE_SLOTS || p->tot_len > FRAME_MAX)
        return ERR_OK;
    struct frame *f = &wire[(wire_head + wire_count) % WIRE_SLOTS];
    f->len = (uint16_t)pbuf_copy_partial(p, f->data, p->tot_len, 0);
    wire_count++;
    return ERR_OK;
}

static err_t fake_init(struct netif *n) {
    n->name[0] = 'h';
    n->name[1] = 't';
    n->output = fake_output;
    n->mtu = 1500;
    return ERR_OK;
}

static struct pbuf *frame_pbuf(const struct frame *f) {
    if (split_first == 0 || f->len <= split_first) {
        struct pbuf *p = pbuf_alloc(PBUF_RAW, f->len, PBUF_POOL);
        if (p != NULL)
            pbuf_take(p, f->data, f->len);
        return p;
    }
    struct pbuf *head = pbuf_alloc(PBUF_RAW, (u16_t)split_first, PBUF_POOL);
    if (head == NULL)
        return NULL;
    for (unsigned off = split_first; off < f->len; off += split_piece) {
        unsigned n = f->len - off < split_piece ? f->len - off : split_piece;
        struct pbuf *q = pbuf_alloc(PBUF_RAW, (u16_t)n, PBUF_POOL);
        if (q == NULL || q->next != NULL) {
            if (q != NULL)
                pbuf_free(q);
            pbuf_free(head);
            return NULL;
        }
        pbuf_cat(head, q);
    }
    pbuf_take(head, f->data, f->len);
    return head;
}

static void pump(void) {
    unsigned guard = 0;
    while (wire_count > 0 && guard++ < 10000) {
        struct frame *f = &wire[wire_head];
        wire_head = (wire_head + 1) % WIRE_SLOTS;
        wire_count--;
        struct pbuf *p = frame_pbuf(f);
        if (p != NULL && nif.input(p, &nif) != ERR_OK)
            pbuf_free(p);
    }
}

static uint32_t ev;
static bool forced_wake;
static void tick(void) {
    now_ms++;
    sys_check_timeouts();
    pump();
    if (forced_wake) {
        forced_wake = false;
        ev |= 2u;
    }
}

/* ---- the port lock and the wrapped transport calls ---------------------- */

static int lock_depth;
static uint32_t lock_calls, lock_misuse, transport_unlocked, crypto_locked, alloc_locked;

static void fake_lock(void *ctx) {
    (void)ctx;
    if (lock_depth != 0)
        lock_misuse++;
    lock_depth++;
    lock_calls++;
}

static void fake_unlock(void *ctx) {
    (void)ctx;
    if (lock_depth != 1)
        lock_misuse++;
    lock_depth--;
}

static const zn_tls_bio_lock_t port_lock = {fake_lock, fake_unlock, NULL};

zn_status_t __real_zn_tcp_rx_read(zn_tcp_rx_t *rx, const zn_identity_t *id, uint8_t *buf,
                                  size_t len, size_t *n);
zn_status_t __wrap_zn_tcp_rx_read(zn_tcp_rx_t *rx, const zn_identity_t *id, uint8_t *buf,
                                  size_t len, size_t *n) {
    if (lock_depth != 1)
        transport_unlocked++;
    return __real_zn_tcp_rx_read(rx, id, buf, len, n);
}

static uint32_t force_tx_block; /* the next n sends get WOULD_BLOCK */
static uint32_t tx_cap;         /* if nonzero, a send takes at most this much */
zn_status_t __real_zn_tcp_tx_write(zn_tcp_tx_t *tx, struct tcp_pcb *pcb, const void *buf,
                                   uint32_t len, uint32_t *written);
zn_status_t __wrap_zn_tcp_tx_write(zn_tcp_tx_t *tx, struct tcp_pcb *pcb, const void *buf,
                                   uint32_t len, uint32_t *written) {
    if (lock_depth != 1)
        transport_unlocked++;
    if (force_tx_block > 0) {
        force_tx_block--;
        forced_wake = true; /* the test plays N32: wake on the next tick */
        *written = 0;
        return ZN_STATUS_WOULD_BLOCK;
    }
    if (tx_cap != 0 && len > tx_cap)
        len = tx_cap;
    return __real_zn_tcp_tx_write(tx, pcb, buf, len, written);
}

struct tcp_pcb *__real_zn_tcp_rx_pcb(const zn_tcp_rx_t *rx, const zn_identity_t *id);
struct tcp_pcb *__wrap_zn_tcp_rx_pcb(const zn_tcp_rx_t *rx, const zn_identity_t *id) {
    if (lock_depth != 1)
        transport_unlocked++;
    return __real_zn_tcp_rx_pcb(rx, id);
}

zn_status_t __real_zn_tcp_rx_info(const zn_tcp_rx_t *rx, const zn_identity_t *id,
                                  zn_tcp_rx_info_t *out);
zn_status_t __wrap_zn_tcp_rx_info(const zn_tcp_rx_t *rx, const zn_identity_t *id,
                                  zn_tcp_rx_info_t *out) {
    if (lock_depth != 1)
        transport_unlocked++;
    return __real_zn_tcp_rx_info(rx, id, out);
}

/* Record cipher calls (AES-GCM) from ssl_msg.o. */
int __real_mbedtls_cipher_auth_encrypt_ext(mbedtls_cipher_context_t *ctx, const unsigned char *iv,
                                           size_t iv_len, const unsigned char *ad, size_t ad_len,
                                           const unsigned char *input, size_t ilen,
                                           unsigned char *output, size_t output_len,
                                           size_t *olen, size_t tag_len);
int __wrap_mbedtls_cipher_auth_encrypt_ext(mbedtls_cipher_context_t *ctx, const unsigned char *iv,
                                           size_t iv_len, const unsigned char *ad, size_t ad_len,
                                           const unsigned char *input, size_t ilen,
                                           unsigned char *output, size_t output_len,
                                           size_t *olen, size_t tag_len) {
    if (lock_depth != 0)
        crypto_locked++;
    return __real_mbedtls_cipher_auth_encrypt_ext(ctx, iv, iv_len, ad, ad_len, input, ilen,
                                                  output, output_len, olen, tag_len);
}
int __real_mbedtls_cipher_auth_decrypt_ext(mbedtls_cipher_context_t *ctx, const unsigned char *iv,
                                           size_t iv_len, const unsigned char *ad, size_t ad_len,
                                           const unsigned char *input, size_t ilen,
                                           unsigned char *output, size_t output_len,
                                           size_t *olen, size_t tag_len);
int __wrap_mbedtls_cipher_auth_decrypt_ext(mbedtls_cipher_context_t *ctx, const unsigned char *iv,
                                           size_t iv_len, const unsigned char *ad, size_t ad_len,
                                           const unsigned char *input, size_t ilen,
                                           unsigned char *output, size_t output_len,
                                           size_t *olen, size_t tag_len) {
    if (lock_depth != 0)
        crypto_locked++;
    return __real_mbedtls_cipher_auth_decrypt_ext(ctx, iv, iv_len, ad, ad_len, input, ilen,
                                                  output, output_len, olen, tag_len);
}

/* Mbed TLS calls the client's context makes, to prove a failed bio calls
 * none. */

#include "mbedtls/pk.h"
#include "mbedtls/x509_crt.h"
#include "tls_client.h"
#include "trust.h"

/* Client calls into Mbed TLS that could carry application bytes. */
static uint32_t client_ssl_writes;
int __real_mbedtls_ssl_write(mbedtls_ssl_context *ssl, const unsigned char *buf, size_t len);
int __wrap_mbedtls_ssl_write(mbedtls_ssl_context *ssl, const unsigned char *buf, size_t len);

/* ---- the Mbed TLS platform hooks of the pinned rp2 configuration -------- */

enum { SIDE_SERVER = 0, SIDE_CLIENT = 1 };
static int side = SIDE_SERVER;
static int32_t live_tls[2];
static uint32_t tls_allocs[2], tls_fail_at; /* client allocation to fail, 1-based */
static uint32_t tls_refused;

int __wrap_mbedtls_ssl_write(mbedtls_ssl_context *ssl, const unsigned char *buf, size_t len) {
    if (side == SIDE_CLIENT)
        client_ssl_writes++;
    return __real_mbedtls_ssl_write(ssl, buf, len);
}

void *m_tracked_calloc(size_t nmemb, size_t size) {
    if (lock_depth != 0)
        alloc_locked++;
    if (side == SIDE_CLIENT) {
        tls_allocs[SIDE_CLIENT]++;
        if (tls_fail_at != 0 && tls_allocs[SIDE_CLIENT] == tls_fail_at) {
            tls_refused++;
            return NULL;
        }
    } else {
        tls_allocs[SIDE_SERVER]++;
    }
    size_t *p = calloc(1, sizeof(size_t) * 2 + nmemb * size);
    if (p == NULL)
        return NULL;
    p[0] = (size_t)side;
    live_tls[side]++;
    return p + 2;
}

void m_tracked_free(void *ptr) {
    if (ptr == NULL)
        return;
    size_t *p = (size_t *)ptr - 2;
    live_tls[p[0]]--;
    free(p);
}

int mbedtls_hardware_poll(void *data, unsigned char *output, size_t len, size_t *olen) {
    (void)data;
    static uint32_t s = 0x5eed;
    for (size_t i = 0; i < len; i++) {
        s = s * 1664525u + 1013904223u;
        output[i] = (unsigned char)(s >> 24);
    }
    *olen = len;
    return 0;
}

#define CLOCK_SET   1767225600 /* 2026-01-01 */
#define CLOCK_UNSET 1609459200 /* 2021-01-01: the stock image after a hard reset */
static time_t clock_s = CLOCK_SET;
time_t rp2_rtctime_seconds(time_t *timer) {
    (void)timer;
    return clock_s;
}
mbedtls_ms_time_t mbedtls_ms_time(void) { return (mbedtls_ms_time_t)clock_s * 1000; }

/* ---- profile_vfs stand-ins for the extracted N34 functions -------------- */

static uint32_t mount_gen = 5;
static int mount_attached = 1;
uint32_t zpv_generation(void) { return mount_gen; }
int zpv_attached(void) { return mount_attached; }

/* ---- fixtures ----------------------------------------------------------- */

static const char *fixdir;
struct blob {
    uint8_t d[4096];
    size_t n;
};
static void load(const char *name, struct blob *b) {
    char path[512];
    snprintf(path, sizeof path, "%s/%s", fixdir, name);
    FILE *f = fopen(path, "rb");
    if (f == NULL) {
        printf("FAIL fixture %s missing\n", name);
        exit(1);
    }
    b->n = fread(b->d, 1, sizeof b->d, f);
    fclose(f);
}
static struct blob fx_ca, fx_ca_pem, fx_other_ca;
static struct blob fx_crt[4], fx_key[4];
enum { LEAF_GOOD, LEAF_EXPIRED, LEAF_FUTURE, LEAF_WRONGCA, LEAF_PSK };
static const char *leaf_names[4] = {"good", "expired", "future", "wrongca"};

/* An anchor as zt_load would leave it: bytes, form, generation. */
static zt_anchor_t anchor;
static void set_anchor(const uint8_t *d, size_t n) {
    memset(&anchor, 0, sizeof anchor);
    if (n > ZT_MAX)
        return;
    memcpy(anchor.der, d, n);
    anchor.len = (uint16_t)n;
    anchor.form = (uint8_t)zt_form_of(d, n);
    if (anchor.form == ZT_FORM_DER && zt_der_shape(d, n) != ZT_OK)
        anchor.form = ZT_FORM_NONE;
    if (anchor.form == ZT_FORM_PEM)
        anchor.der[n] = 0;
    anchor.generation = anchor.form == ZT_FORM_NONE ? 0 : mount_gen;
}

/* ---- the TLS server peer ------------------------------------------------ */

#define HOST_ADDR PP_HTONL(LWIP_MAKEU32(10, 0, 0, 1))
#define PORT_TLS 443

static const unsigned char psk[16] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16};
static const int psk_suites[] = {MBEDTLS_TLS_PSK_WITH_AES_128_GCM_SHA256, 0};
static mbedtls_entropy_context entropy;
static mbedtls_ctr_drbg_context drbg;
static mbedtls_ssl_config sconf;
static bool sconf_live;
static mbedtls_x509_crt scrt;
static mbedtls_pk_context skey;
static char sni_seen[64];
static int sni_calls;

static int srv_sni(void *p, mbedtls_ssl_context *ssl, const unsigned char *name, size_t len) {
    (void)p;
    (void)ssl;
    sni_calls++;
    if (len >= sizeof sni_seen)
        len = sizeof sni_seen - 1;
    memcpy(sni_seen, name, len);
    sni_seen[len] = 0;
    return 0;
}

static struct tcp_pcb *listener;
#define SRV_IN 8192
static struct {
    struct tcp_pcb *pcb;
    bool active, ready, fin, closed_notify, broken;
    mbedtls_ssl_context ssl;
    uint8_t in[SRV_IN];
    size_t in_len;
    uint8_t got[4096];
    size_t got_len;
    uint32_t raw_in; /* TCP bytes the server received */
    int last_ret;
} srv;

static void srv_err(void *arg, err_t err) {
    (void)arg;
    (void)err;
    srv.pcb = NULL;
}

static err_t srv_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)arg;
    (void)err;
    (void)pcb;
    if (p == NULL) {
        srv.fin = true;
        return ERR_OK;
    }
    if (srv.in_len + p->tot_len > SRV_IN)
        return ERR_MEM;
    pbuf_copy_partial(p, srv.in + srv.in_len, p->tot_len, 0);
    srv.in_len += p->tot_len;
    srv.raw_in += p->tot_len;
    pbuf_free(p);
    return ERR_OK;
}

static int srv_bio_send(void *ctx, const unsigned char *buf, size_t len) {
    (void)ctx;
    if (srv.pcb == NULL)
        return MBEDTLS_ERR_SSL_INTERNAL_ERROR;
    size_t n = tcp_sndbuf(srv.pcb);
    if (n > len)
        n = len;
    if (n == 0 || tcp_write(srv.pcb, buf, (u16_t)n, TCP_WRITE_FLAG_COPY) != ERR_OK)
        return MBEDTLS_ERR_SSL_WANT_WRITE;
    tcp_output(srv.pcb);
    return (int)n;
}

static int srv_bio_recv(void *ctx, unsigned char *buf, size_t len) {
    (void)ctx;
    size_t n = srv.in_len < len ? srv.in_len : len;
    if (n == 0)
        return srv.fin ? 0 : MBEDTLS_ERR_SSL_WANT_READ;
    memcpy(buf, srv.in, n);
    memmove(srv.in, srv.in + n, srv.in_len - n);
    srv.in_len -= n;
    if (srv.pcb != NULL)
        tcp_recved(srv.pcb, (u16_t)n);
    return (int)n;
}

static err_t srv_accept(void *arg, struct tcp_pcb *pcb, err_t err) {
    (void)arg;
    if (err != ERR_OK || pcb == NULL || srv.active) {
        if (pcb != NULL)
            tcp_abort(pcb);
        return ERR_ABRT;
    }
    memset(&srv, 0, sizeof srv);
    srv.active = true;
    srv.pcb = pcb;
    tcp_err(pcb, srv_err);
    tcp_recv(pcb, srv_recv);
    tcp_nagle_disable(pcb);
    int old = side;
    side = SIDE_SERVER;
    mbedtls_ssl_init(&srv.ssl);
    if (mbedtls_ssl_setup(&srv.ssl, &sconf) != 0)
        srv.broken = true;
    side = old;
    mbedtls_ssl_set_bio(&srv.ssl, NULL, srv_bio_send, srv_bio_recv, NULL);
    return ERR_OK;
}

/* One server turn: handshake, then read and echo back. */
static void srv_step(void) {
    if (!srv.active || srv.broken)
        return;
    int old = side;
    side = SIDE_SERVER;
    if (!srv.ready) {
        int r = mbedtls_ssl_handshake(&srv.ssl);
        if (r == 0)
            srv.ready = true;
        else if (r != MBEDTLS_ERR_SSL_WANT_READ && r != MBEDTLS_ERR_SSL_WANT_WRITE) {
            srv.broken = true;
            srv.last_ret = r;
        }
    }
    if (srv.ready && !srv.closed_notify) {
        unsigned char buf[1024];
        int r = mbedtls_ssl_read(&srv.ssl, buf, sizeof buf);
        if (r > 0) {
            if (srv.got_len + (size_t)r <= sizeof srv.got)
                memcpy(srv.got + srv.got_len, buf, (size_t)r);
            srv.got_len += (size_t)r;
            int w = mbedtls_ssl_write(&srv.ssl, buf, (size_t)r);
            if (w != r)
                srv.broken = true; /* small echoes fit in one record */
        } else if (r == MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY) {
            srv.closed_notify = true;
        } else if (r != MBEDTLS_ERR_SSL_WANT_READ && r != MBEDTLS_ERR_SSL_WANT_WRITE) {
            srv.broken = true;
            srv.last_ret = r;
        }
    }
    side = old;
}

static void srv_end(void) {
    if (srv.pcb != NULL) {
        struct tcp_pcb *p = srv.pcb;
        srv.pcb = NULL;
        tcp_arg(p, NULL);
        tcp_err(p, NULL);
        tcp_recv(p, NULL);
        tcp_abort(p);
    }
    if (srv.active) {
        int old = side;
        side = SIDE_SERVER;
        mbedtls_ssl_free(&srv.ssl);
        side = old;
    }
    srv.active = false;
}

/* Server configuration for the next connection: a leaf, or PSK only. */
static void srv_config(int leaf) {
    side = SIDE_SERVER;
    if (sconf_live) {
        mbedtls_ssl_config_free(&sconf);
        mbedtls_x509_crt_free(&scrt);
        mbedtls_pk_free(&skey);
    }
    mbedtls_ssl_config_init(&sconf);
    mbedtls_x509_crt_init(&scrt);
    mbedtls_pk_init(&skey);
    sconf_live = true;
    mbedtls_ssl_config_defaults(&sconf, MBEDTLS_SSL_IS_SERVER, MBEDTLS_SSL_TRANSPORT_STREAM,
                                MBEDTLS_SSL_PRESET_DEFAULT);
    mbedtls_ssl_conf_rng(&sconf, mbedtls_ctr_drbg_random, &drbg);
    mbedtls_ssl_conf_sni(&sconf, srv_sni, NULL);
    if (leaf == LEAF_PSK) {
        mbedtls_ssl_conf_ciphersuites(&sconf, psk_suites);
        mbedtls_ssl_conf_psk(&sconf, psk, sizeof psk, (const unsigned char *)"zn", 2);
        return;
    }
    if (mbedtls_x509_crt_parse_der(&scrt, fx_crt[leaf].d, fx_crt[leaf].n) != 0 ||
        mbedtls_pk_parse_key(&skey, fx_key[leaf].d, fx_key[leaf].n, NULL, 0,
                             mbedtls_ctr_drbg_random, &drbg) != 0 ||
        mbedtls_ssl_conf_own_cert(&sconf, &scrt, &skey) != 0) {
        printf("FAIL server fixture %s\n", leaf_names[leaf]);
        exit(1);
    }
}

/* ---- the client --------------------------------------------------------- */

static void ignore(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    (void)index;
    (void)generation;
    (void)flags;
}

#define EV_R 1u
#define EV_W 2u
static void record_signal(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    (void)index;
    (void)generation;
    if (flags & (ZN_TCP_RX_SIGNAL_READABLE | ZN_TCP_RX_SIGNAL_LOST))
        ev |= EV_R;
    if ((flags >> ZN_TCP_RX_SIGNAL_TX_SHIFT) & ZN_TCP_TX_WAKE_WRITABLE)
        ev |= EV_W;
}

static zn_tcp_connect_t table;
static zn_tcp_rx_t rx;
static zn_tcp_close_t cl;
static zn_tcp_tx_t tx;
static zn_tls_client_t cli;
static zn_identity_t cid;
static uint32_t sequence = 1;
static int32_t base_heap, base_pool, base_tcp;

static uint32_t tx_sent(void *ctx, uint16_t index, struct tcp_pcb *pcb, uint16_t len) {
    (void)ctx;
    (void)index;
    return zn_tcp_tx_sent(&tx, pcb, len);
}
static uint32_t tx_poll(void *ctx, uint16_t index, struct tcp_pcb *pcb) {
    (void)ctx;
    (void)index;
    return zn_tcp_tx_poll(&tx, pcb);
}

static void client_free(void) {
    int old = side;
    side = SIDE_CLIENT;
    zn_tls_client_free(&cli);
    side = old;
}

static void drain(void) {
    lwip_fail_at = 0;
    force_tx_block = 0;
    tx_cap = 0;
    tls_fail_at = 0;
    client_free();
    zn_tcp_close_reset(&cl, 0xffffffffu);
    for (unsigned i = 0; i < ZN_TCP_RX_INDICES; i++) {
        if (rx.entries[i].info.state != ZN_TCP_RX_FREE)
            zn_tcp_rx_release(&rx, &rx.entries[i].identity);
        if (table.entries[i].result.state != ZN_TCP_CONNECT_FREE)
            zn_tcp_connect_release(&table, &table.entries[i].identity);
    }
    srv_end();
    for (uint32_t i = 0; i < 2 * TCP_MSL + 5000; i++)
        tick();
}

static int failures_at_start;
static void start(const char *name, int leaf) {
    static bool ready;
    drain();
    current = name;
    failures_at_start = failures;
    printf("case %s\n", name);
    wire_head = wire_count = 0;
    split_first = split_piece = 0;
    lock_calls = lock_misuse = transport_unlocked = crypto_locked = alloc_locked = 0;
    tls_refused = 0;
    tls_allocs[0] = tls_allocs[1] = 0;
    lwip_calls = 0;
    client_ssl_writes = 0;
    clock_s = CLOCK_SET;
    mount_attached = 1;
    sni_calls = 0;
    sni_seen[0] = 0;
    if (!ready) {
        lwip_init();
        ip4_addr_t a, m, g;
        IP4_ADDR(&a, 10, 0, 0, 1);
        IP4_ADDR(&m, 255, 255, 255, 0);
        IP4_ADDR(&g, 0, 0, 0, 0);
        netif_add(&nif, &a, &m, &g, NULL, fake_init, ip4_input);
        netif_set_default(&nif);
        netif_set_up(&nif);
        netif_set_link_up(&nif);
        struct tcp_pcb *l = tcp_new_ip_type(IPADDR_TYPE_V4);
        tcp_bind(l, IP4_ADDR_ANY, PORT_TLS);
        listener = tcp_listen_with_backlog(l, 4);
        tcp_accept(listener, srv_accept);
        side = SIDE_SERVER;
        mbedtls_entropy_init(&entropy);
        mbedtls_ctr_drbg_init(&drbg);
        mbedtls_ctr_drbg_seed(&drbg, mbedtls_entropy_func, &entropy,
                              (const unsigned char *)"zn-n36", 6);
        ready = true;
    }
    srv_config(leaf);
    set_anchor(fx_ca.d, fx_ca.n);
    zn_tcp_connect_init(&table, ignore, NULL);
    zn_tcp_rx_init(&rx, record_signal, NULL, 1024, 12);
    zn_tcp_rx_hooks_t hooks = {tx_sent, tx_poll, NULL};
    zn_tcp_rx_hooks(&rx, &hooks);
    zn_tcp_close_init(&cl);
    zn_tcp_tx_init(&tx);
    base_heap = live_heap;
    base_pool = live_pool;
    base_tcp = live_tcp;
    live_tls[SIDE_CLIENT] = 0;
}

static bool lock_rules(void) {
    if (lock_depth != 0 || lock_misuse != 0 || transport_unlocked != 0 || crypto_locked != 0 ||
        alloc_locked != 0) {
        printf("     lock depth %d misuse %u transport unlocked %u crypto locked %u "
               "alloc locked %u\n",
               lock_depth, lock_misuse, transport_unlocked, crypto_locked, alloc_locked);
        return false;
    }
    return true;
}

static void finish(void) {
    if (failures == failures_at_start)
        printf("ok   %s\n", current);
}

/* Connects and adopts the stream. */
static bool connect_stream(void) {
    cid = (zn_identity_t){.vm_epoch = 1, .generation = 3, .interface_epoch = 7,
                          .sequence = sequence++, .index = 1, .slot = 2, .reserved = 0};
    if (zn_tcp_connect_start(&table, &cid, cid.interface_epoch, HOST_ADDR, PORT_TLS, now_ms,
                             5000) != ZN_STATUS_OK)
        return false;
    pump();
    return srv.active && zn_tcp_rx_adopt(&rx, &table, &cid) == ZN_STATUS_OK;
}

static const char *host = "tls.test";
static int check_clock = 1;
static zn_status_t c_start(void) {
    zn_tls_client_params_t p = {
        .anchor = &anchor, .host = host, .check_clock = check_clock,
        .utc_year = clock_s >= CLOCK_SET ? 2026 : 2021,
        .f_rng = mbedtls_ctr_drbg_random, .p_rng = &drbg,
        .rx = &rx, .tx = &tx, .id = &cid, .lock = &port_lock};
    side = SIDE_CLIENT;
    zn_status_t st = zn_tls_client_start(&cli, &p);
    side = SIDE_SERVER;
    return st;
}
static zn_status_t c_handshake(void) {
    side = SIDE_CLIENT;
    zn_status_t st = zn_tls_client_handshake(&cli);
    side = SIDE_SERVER;
    return st;
}
static zn_status_t c_write(const void *b, size_t len, size_t *w) {
    side = SIDE_CLIENT;
    zn_status_t st = zn_tls_client_write(&cli, b, len, w);
    side = SIDE_SERVER;
    return st;
}
static zn_status_t c_read(void *b, size_t len, size_t *n) {
    side = SIDE_CLIENT;
    zn_status_t st = zn_tls_client_read(&cli, b, len, n);
    side = SIDE_SERVER;
    return st;
}
static zn_status_t c_close_notify(void) {
    side = SIDE_CLIENT;
    zn_status_t st = zn_tls_client_close_notify(&cli);
    side = SIDE_SERVER;
    return st;
}

/* Drives the handshake to an end; records the distinct wait directions. */
static bool saw_read, saw_write;
static zn_status_t handshake(void) {
    saw_read = saw_write = false;
    for (int guard = 0; guard < 4000; guard++) {
        zn_status_t st = c_handshake();
        if (st != ZN_STATUS_WOULD_BLOCK) {
            return st;
        }
        if (cli.bio.want == ZN_TLS_BIO_WANT_READ)
            saw_read = true;
        if (cli.bio.want == ZN_TLS_BIO_WANT_WRITE)
            saw_write = true;
        srv_step();
        tick();
    }
    return ZN_STATUS_WOULD_BLOCK;
}

static const char request[] = "GET / HTTP/1.1\r\nHost: tls.test\r\n\r\n";

/* The request is never written, in any form, before a verified handshake:
 * the client made no ssl_write and the server application read nothing. */
static bool no_request(void) {
    for (int i = 0; i < 50; i++) {
        srv_step();
        tick();
    }
    if (client_ssl_writes != 0 || srv.got_len != 0) {
        printf("     ssl writes %u server got %zu\n", client_ssl_writes, srv.got_len);
        return false;
    }
    return true;
}

/* A verification or handshake failure: sticky, the code expected, nothing
 * further reaches Mbed TLS, the request is refused and never sent. */
static void expect_fail(uint8_t code) {
    zn_status_t st = handshake();
    CHECK(st != ZN_STATUS_OK && st != ZN_STATUS_WOULD_BLOCK && st != ZN_STATUS_BUSY);
    CHECK(cli.state == ZN_TLS_CLIENT_FAILED);
    if (cli.code != code)
        printf("     code %u want %u flags 0x%x tls %d status %d\n", cli.code, code,
               cli.verify_flags, cli.tls_err, (int)st);
    CHECK(cli.code == code);
    CHECK(c_handshake() == st);
    size_t w = 1;
    CHECK(c_write(request, sizeof request - 1, &w) == ZN_STATUS_INVALID && w == 0);
    uint8_t b[16];
    size_t n = 1;
    CHECK(c_read(b, sizeof b, &n) == ZN_STATUS_INVALID && n == 0);
    CHECK(c_close_notify() == ZN_STATUS_INVALID);
    CHECK(no_request());
    CHECK(!srv.ready);
}

/* A start refused before any TLS byte: nothing was sent at all. */
static void expect_refused(uint8_t code) {
    uint32_t raw = srv.raw_in;
    zn_status_t st = c_start();
    CHECK(st == ZN_STATUS_IO);
    CHECK(cli.state == ZN_TLS_CLIENT_FAILED && cli.code == code);
    CHECK(c_handshake() == ZN_STATUS_IO);
    size_t w = 1;
    CHECK(c_write(request, sizeof request - 1, &w) == ZN_STATUS_INVALID);
    CHECK(no_request());
    CHECK(srv.raw_in == raw); /* not even a ClientHello */
    CHECK(lock_calls == 0);
}

static void close_stream(void) { zn_tcp_close_stream(&cl, &rx, &cid, now_ms, 1000); }

static void end_case(void) {
    client_free();
    client_free(); /* repeated cleanup */
    close_stream();
    CHECK(live_tls[SIDE_CLIENT] == 0);
    CHECK(lock_rules());
}

/* Exchanges the request and its echo, answering BUSY with the holder. */
static bool exchange(uint32_t *busy) {
    uint8_t got[256];
    size_t off = 0, gl = 0, L = sizeof request - 1;
    for (int guard = 0; guard < 20000 && (off < L || gl < L); guard++) {
        if (off < L) {
            size_t w = 0;
            zn_status_t st = c_write(request + off, L - off, &w);
            if (st == ZN_STATUS_OK)
                off += w;
            else if (st != ZN_STATUS_WOULD_BLOCK)
                return false;
        }
        size_t n = 0;
        zn_status_t st = c_read(got + gl, sizeof got - gl, &n);
        if (st == ZN_STATUS_BUSY) {
            (*busy)++;
            /* N35 caller handling: call the holder at once. */
            if (cli.bio.hold != ZN_TLS_BIO_OP_WRITE)
                return false;
            continue;
        }
        if (st == ZN_STATUS_OK) {
            if (n == 0)
                return false;
            gl += n;
        } else if (st != ZN_STATUS_WOULD_BLOCK) {
            return false;
        }
        srv_step();
        tick();
    }
    return gl == L && memcmp(got, request, L) == 0 && srv.got_len == L;
}

/* ---- cases -------------------------------------------------------------- */

static void case_valid(void) {
    start("valid chain, name and dates with SNI", LEAF_GOOD);
    CHECK(connect_stream());
    CHECK(c_start() == ZN_STATUS_OK);
    CHECK(cli.state == ZN_TLS_CLIENT_HANDSHAKE);
    size_t w = 1;
    CHECK(c_write(request, 4, &w) == ZN_STATUS_INVALID && w == 0); /* before the handshake */
    CHECK(handshake() == ZN_STATUS_OK);
    CHECK(cli.state == ZN_TLS_CLIENT_READY && cli.code == ZN_TLS_OK);
    CHECK(saw_read);
    CHECK(sni_calls == 1 && strcmp(sni_seen, "tls.test") == 0);
    CHECK(mbedtls_ssl_get_verify_result(&cli.ssl) == 0);
    CHECK(srv.ready);
    uint32_t busy = 0;
    CHECK(exchange(&busy));
    CHECK(lock_rules());
    end_case();
    finish();
}

static void case_pem_anchor(void) {
    start("PEM anchor with its terminating NUL", LEAF_GOOD);
    set_anchor(fx_ca_pem.d, fx_ca_pem.n);
    CHECK(anchor.form == ZT_FORM_PEM && zt_parse_len(&anchor) == fx_ca_pem.n + 1);
    CHECK(connect_stream());
    CHECK(c_start() == ZN_STATUS_OK);
    CHECK(handshake() == ZN_STATUS_OK);
    end_case();
    finish();
}

static void case_wrong_name(void) {
    start("wrong name", LEAF_GOOD);
    host = "other.test";
    CHECK(connect_stream());
    CHECK(c_start() == ZN_STATUS_OK);
    expect_fail(ZN_TLS_ERR_CERT_NAME);
    CHECK(cli.verify_flags & MBEDTLS_X509_BADCERT_CN_MISMATCH);
    CHECK(sni_calls == 1 && strcmp(sni_seen, "other.test") == 0);
    host = "tls.test";
    end_case();
    finish();
}

static void case_name_suffix(void) {
    start("name that only shares a suffix", LEAF_GOOD);
    host = "a.tls.test";
    CHECK(connect_stream());
    CHECK(c_start() == ZN_STATUS_OK);
    expect_fail(ZN_TLS_ERR_CERT_NAME);
    host = "tls.test";
    end_case();
    finish();
}

static void case_expired(void) {
    start("expired leaf", LEAF_EXPIRED);
    CHECK(connect_stream());
    CHECK(c_start() == ZN_STATUS_OK);
    expect_fail(ZN_TLS_ERR_CERT_TIME);
    CHECK(cli.verify_flags & MBEDTLS_X509_BADCERT_EXPIRED);
    end_case();
    finish();
}

static void case_future(void) {
    start("leaf not yet valid", LEAF_FUTURE);
    CHECK(connect_stream());
    CHECK(c_start() == ZN_STATUS_OK);
    expect_fail(ZN_TLS_ERR_CERT_TIME);
    CHECK(cli.verify_flags & MBEDTLS_X509_BADCERT_FUTURE);
    end_case();
    finish();
}

static void case_wrong_ca(void) {
    start("leaf from another CA with the same issuer name", LEAF_WRONGCA);
    CHECK(connect_stream());
    CHECK(c_start() == ZN_STATUS_OK);
    expect_fail(ZN_TLS_ERR_CERT_CHAIN);
    CHECK(cli.verify_flags & MBEDTLS_X509_BADCERT_NOT_TRUSTED);
    end_case();
    finish();
}

static void case_anchor_is_other_ca(void) {
    start("anchor is a different CA", LEAF_GOOD);
    set_anchor(fx_other_ca.d, fx_other_ca.n);
    CHECK(connect_stream());
    CHECK(c_start() == ZN_STATUS_OK);
    expect_fail(ZN_TLS_ERR_CERT_CHAIN);
    end_case();
    finish();
}

static void case_bad_anchor(void) {
    start("malformed, empty and stale anchors fail before any byte", LEAF_GOOD);
    CHECK(connect_stream());
    /* empty: zt_load leaves nothing */
    set_anchor(fx_ca.d, 0);
    expect_refused(ZN_TLS_ERR_TLS);
    client_free();
    /* truncated DER: also refused by the N34 shape check */
    set_anchor(fx_ca.d, fx_ca.n - 10);
    expect_refused(ZN_TLS_ERR_TLS);
    client_free();
    /* right outer shape, wrong content: N34 accepts it, Mbed TLS must not */
    static uint8_t junk[64] = {0x30, 0x0c, 0x30, 0x02, 0x05, 0x00, 0x30, 0x02,
                               0x05, 0x00, 0x03, 0x02, 0x00, 0x00};
    set_anchor(junk, 14);
    CHECK(zt_current(&anchor) == ZT_OK && anchor.form == ZT_FORM_DER);
    expect_refused(ZN_TLS_ERR_TLS);
    CHECK(cli.tls_err != 0);
    client_free();
    /* PEM armour around garbage */
    static const char bad_pem[] = "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n";
    set_anchor((const uint8_t *)bad_pem, sizeof bad_pem - 1);
    CHECK(anchor.form == ZT_FORM_PEM);
    expect_refused(ZN_TLS_ERR_TLS);
    client_free();
    /* a PEM bundle whose second certificate does not parse: modtls refuses
     * it although the first is the right anchor */
    static char bundle[4096];
    size_t bl = fx_ca_pem.n;
    memcpy(bundle, fx_ca_pem.d, bl);
    memcpy(bundle + bl, bad_pem, sizeof bad_pem - 1);
    bl += sizeof bad_pem - 1;
    set_anchor((const uint8_t *)bundle, bl);
    CHECK(anchor.form == ZT_FORM_PEM);
    expect_refused(ZN_TLS_ERR_TLS);
    CHECK(cli.tls_err == MBEDTLS_ERR_X509_INVALID_FORMAT);
    client_free();
    /* a good anchor after the volume was detached and reattached */
    set_anchor(fx_ca.d, fx_ca.n);
    mount_gen++;
    expect_refused(ZN_TLS_ERR_TLS);
    client_free();
    /* a good anchor while the volume is detached */
    set_anchor(fx_ca.d, fx_ca.n);
    mount_attached = 0;
    expect_refused(ZN_TLS_ERR_TLS);
    mount_attached = 1;
    end_case();
    finish();
}

static void case_clock(void) {
    start("unset clock: ERR_CLOCK when checked, cert-time otherwise", LEAF_GOOD);
    CHECK(connect_stream());
    clock_s = CLOCK_UNSET;
    check_clock = 1;
    expect_refused(ZN_TLS_ERR_CLOCK);
    CHECK(cli.live == 0); /* nothing allocated */
    client_free();
    /* V1 check_clock=False: Mbed TLS still checks dates and refuses. */
    check_clock = 0;
    CHECK(c_start() == ZN_STATUS_OK);
    expect_fail(ZN_TLS_ERR_CERT_TIME);
    CHECK(cli.verify_flags & MBEDTLS_X509_BADCERT_FUTURE);
    check_clock = 1;
    end_case();
    finish();
}

static void case_clock_unchecked_valid(void) {
    start("check_clock off on a set clock still verifies", LEAF_WRONGCA);
    check_clock = 0;
    CHECK(connect_stream());
    CHECK(c_start() == ZN_STATUS_OK);
    expect_fail(ZN_TLS_ERR_CERT_CHAIN);
    check_clock = 1;
    end_case();
    finish();
}

static void case_psk_only(void) {
    start("no unverified fallback: a server without certificates", LEAF_PSK);
    CHECK(connect_stream());
    CHECK(c_start() == ZN_STATUS_OK);
    expect_fail(ZN_TLS_ERR_TLS);
    end_case();
    finish();
}

static void case_args(void) {
    start("arguments", LEAF_GOOD);
    CHECK(zn_tls_client_start(NULL, NULL) == ZN_STATUS_INVALID);
    CHECK(connect_stream());
    host = "";
    CHECK(c_start() == ZN_STATUS_INVALID && cli.state == ZN_TLS_CLIENT_NONE && !cli.live);
    host = NULL;
    CHECK(c_start() == ZN_STATUS_INVALID);
    host = "tls.test";
    CHECK(zn_tls_client_handshake(NULL) == ZN_STATUS_INVALID);
    CHECK(c_handshake() == ZN_STATUS_INVALID); /* never started */
    zn_tls_client_free(NULL);
    CHECK(zn_tls_client_eof(NULL) == ZN_TLS_BIO_EOF_NONE);
    end_case();
    finish();
}

static void case_directions(void) {
    start("both wait directions during the handshake", LEAF_GOOD);
    CHECK(connect_stream());
    CHECK(c_start() == ZN_STATUS_OK);
    force_tx_block = 3;
    CHECK(handshake() == ZN_STATUS_OK);
    CHECK(saw_read && saw_write);
    uint32_t busy = 0;
    CHECK(exchange(&busy));
    end_case();
    finish();
}

static void case_busy(void) {
    start("BUSY answered at once by the holding write", LEAF_GOOD);
    CHECK(connect_stream());
    CHECK(c_start() == ZN_STATUS_OK);
    CHECK(handshake() == ZN_STATUS_OK);
    size_t L = sizeof request - 1, w = 0;
    force_tx_block = 1;
    CHECK(c_write(request, L, &w) == ZN_STATUS_WOULD_BLOCK);
    CHECK(cli.bio.hold == ZN_TLS_BIO_OP_WRITE);
    uint8_t hw = cli.bio.hold_want;
    CHECK(hw != ZN_TLS_BIO_WANT_NONE);
    /* Another operation is refused with the holder's direction ... */
    CHECK(c_close_notify() == ZN_STATUS_BUSY && cli.bio.want == hw);
    CHECK(c_write(request, L - 1, &w) == ZN_STATUS_BUSY && w == 0 && cli.bio.want == hw);
    /* ... and the holder is called at once, without waiting for an event. */
    zn_status_t st = ZN_STATUS_WOULD_BLOCK;
    for (int g = 0; g < 200 && st == ZN_STATUS_WOULD_BLOCK; g++) {
        st = c_write(request, L, &w);
        if (st == ZN_STATUS_WOULD_BLOCK)
            tick();
    }
    CHECK(st == ZN_STATUS_OK && w == L);
    CHECK(cli.bio.hold == ZN_TLS_BIO_OP_NONE);
    uint8_t got[64];
    size_t gl = 0;
    for (int g = 0; g < 2000 && gl < L; g++) {
        size_t n = 0;
        st = c_read(got + gl, sizeof got - gl, &n);
        if (st == ZN_STATUS_OK)
            gl += n;
        CHECK(st == ZN_STATUS_OK || st == ZN_STATUS_WOULD_BLOCK);
        srv_step();
        tick();
    }
    CHECK(gl == L && memcmp(got, request, L) == 0 && srv.got_len == L);
    CHECK(c_close_notify() == ZN_STATUS_OK);
    end_case();
    finish();
}

static zn_status_t read_eof(uint8_t *eof) {
    uint8_t b[64];
    for (int guard = 0; guard < 2000; guard++) {
        size_t n = 0;
        zn_status_t st = c_read(b, sizeof b, &n);
        if (st == ZN_STATUS_OK && n == 0) {
            *eof = zn_tls_client_eof(&cli);
            return st;
        }
        if (st != ZN_STATUS_WOULD_BLOCK && st != ZN_STATUS_OK)
            return st;
        srv_step();
        tick();
    }
    return ZN_STATUS_WOULD_BLOCK;
}

static void case_eof(void) {
    start("close_notify EOF and transport EOF are told apart", LEAF_GOOD);
    CHECK(connect_stream());
    CHECK(c_start() == ZN_STATUS_OK);
    CHECK(handshake() == ZN_STATUS_OK);
    int old = side;
    side = SIDE_SERVER;
    for (int g = 0; g < 100 && mbedtls_ssl_close_notify(&srv.ssl) == MBEDTLS_ERR_SSL_WANT_WRITE; g++)
        tick();
    side = old;
    uint8_t eof = 0;
    CHECK(read_eof(&eof) == ZN_STATUS_OK && eof == ZN_TLS_BIO_EOF_NOTIFY);
    CHECK(c_close_notify() == ZN_STATUS_OK || cli.bio.want != ZN_TLS_BIO_WANT_NONE);
    end_case();
    finish();
}

static void case_fin(void) {
    start("transport FIN without close_notify", LEAF_GOOD);
    uint8_t eof = 0;
    CHECK(connect_stream());
    CHECK(c_start() == ZN_STATUS_OK);
    CHECK(handshake() == ZN_STATUS_OK);
    tcp_close(srv.pcb);
    srv.pcb = NULL;
    for (int i = 0; i < 20; i++)
        tick();
    CHECK(read_eof(&eof) == ZN_STATUS_OK && eof == ZN_TLS_BIO_EOF_TRANSPORT);
    end_case();
    finish();
}

static void case_alloc(void) {
    start("every client allocation failed in turn fails closed", LEAF_GOOD);
    CHECK(connect_stream());
    CHECK(c_start() == ZN_STATUS_OK);
    CHECK(handshake() == ZN_STATUS_OK);
    uint32_t total = tls_allocs[SIDE_CLIENT];
    CHECK(total > 5);
    end_case();
    uint32_t ready = 0, failed = 0;
    for (uint32_t k = 1; k <= total; k++) {
        start("every client allocation failed in turn fails closed", LEAF_GOOD);
        CHECK(connect_stream());
        tls_fail_at = k;
        zn_status_t st = c_start();
        if (st == ZN_STATUS_OK)
            st = handshake();
        if (st == ZN_STATUS_OK) {
            /* only if Mbed TLS absorbed the failure and verified anyway */
            CHECK(cli.state == ZN_TLS_CLIENT_READY);
            CHECK(mbedtls_ssl_get_verify_result(&cli.ssl) == 0);
            ready++;
        } else {
            CHECK(st != ZN_STATUS_WOULD_BLOCK);
            /* Mbed TLS reports some failures inside verification as an
             * untrusted chain; either way the client fails closed. */
            CHECK(cli.state == ZN_TLS_CLIENT_FAILED && cli.code != ZN_TLS_OK);
            size_t w = 1;
            CHECK(c_write(request, 4, &w) == ZN_STATUS_INVALID);
            CHECK(no_request());
            failed++;
        }
        tls_fail_at = 0;
        end_case();
    }
    current = "every client allocation failed in turn fails closed";
    printf("note allocations: %u client allocations, %u failed closed, %u verified anyway\n",
           total, failed, ready);
    CHECK(failed > 0);
    finish();
}

int main(int argc, char **argv) {
    if (argc != 2) {
        printf("usage: %s <fixture directory>\n", argv[0]);
        return 2;
    }
    fixdir = argv[1];
    load("ca.der", &fx_ca);
    load("ca.pem", &fx_ca_pem);
    load("other-ca.der", &fx_other_ca);
    for (int i = 0; i < 4; i++) {
        char n[32];
        snprintf(n, sizeof n, "%s.der", leaf_names[i]);
        load(n, &fx_crt[i]);
        snprintf(n, sizeof n, "%s.key", leaf_names[i]);
        load(n, &fx_key[i]);
    }
    case_args();
    case_valid();
    case_pem_anchor();
    case_wrong_name();
    case_name_suffix();
    case_expired();
    case_future();
    case_wrong_ca();
    case_anchor_is_other_ca();
    case_bad_anchor();
    case_clock();
    case_clock_unchecked_valid();
    case_psk_only();
    case_directions();
    case_busy();
    case_eof();
    case_fin();
    case_alloc();
    drain();
    if (failures != 0) {
        printf("%d failures\n", failures);
        return 1;
    }
    printf("tls client host tests: ok\n");
    return 0;
}
