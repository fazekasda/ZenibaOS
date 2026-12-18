/* N35: host tests for firmware/net/tls_bio.c, the nonblocking Mbed TLS
 * transport, over the pinned Mbed TLS with MicroPython's rp2 configuration
 * (ports/rp2/mbedtls/mbedtls_config_port.h, unchanged) and the pinned raw
 * lwIP core. tcp_connect.c (N30) makes the connection, tcp_rx.c (N31) owns
 * the stream, tcp_tx.c (N32) writes to it and tcp_close.c (N33) closes it.
 *
 * The lwIP fakes follow the N31 and N33 harnesses: a clock only the test
 * advances, an IP-layer netif whose output goes to a wire queue that the
 * test loops back into the same stack, frames optionally split into pbuf
 * chains, and mem_malloc and memp_malloc wrapped so a case can fail chosen
 * allocations. The peer is a TLS server on a listener of the same stack:
 * its own Mbed TLS context over the raw PCB, with limits on how many bytes
 * it hands to lwIP and to its Mbed TLS per call, so records arrive split.
 * Both sides use a synthetic pre-shared key (TLS-PSK-WITH-AES-128-GCM-
 * SHA256, enabled in the pinned configuration); N36 owns certificates.
 *
 * Mbed TLS allocates through m_tracked_calloc and m_tracked_free, the names
 * the pinned configuration gives. The test defines them: it counts live
 * blocks per side and can fail the client's n-th allocation. Entropy comes
 * from a deterministic mbedtls_hardware_poll; nothing here is secret.
 *
 * The port lock is a fake that counts its depth. The N31 and N32 calls of
 * tls_bio.o are wrapped at link time and must run with the lock held once;
 * the record cipher calls and every Mbed TLS allocation must run without
 * it. zn_tcp_tx_write can also be made to return WOULD_BLOCK on demand.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>"; the run ends
 * with "tls bio host tests: ok".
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

#define MBEDTLS_ALLOW_PRIVATE_ACCESS
#include "ssl_misc.h" /* test only: srv_hello_request */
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
static uint32_t ssl_calls;
#define WRAP_SSL(name)                                                       \
    int __real_##name(mbedtls_ssl_context *ssl);                             \
    int __wrap_##name(mbedtls_ssl_context *ssl) {                            \
        ssl_calls++;                                                         \
        return __real_##name(ssl);                                           \
    }
WRAP_SSL(mbedtls_ssl_handshake)
WRAP_SSL(mbedtls_ssl_close_notify)
int __real_mbedtls_ssl_write(mbedtls_ssl_context *ssl, const unsigned char *buf, size_t len);
int __wrap_mbedtls_ssl_write(mbedtls_ssl_context *ssl, const unsigned char *buf, size_t len) {
    ssl_calls++;
    return __real_mbedtls_ssl_write(ssl, buf, len);
}
int __real_mbedtls_ssl_read(mbedtls_ssl_context *ssl, unsigned char *buf, size_t len);
int __wrap_mbedtls_ssl_read(mbedtls_ssl_context *ssl, unsigned char *buf, size_t len) {
    ssl_calls++;
    return __real_mbedtls_ssl_read(ssl, buf, len);
}

/* ---- the Mbed TLS platform hooks of the pinned rp2 configuration -------- */

enum { SIDE_SERVER = 0, SIDE_CLIENT = 1 };
static int side = SIDE_SERVER;
static int32_t live_tls[2];
static uint32_t tls_allocs[2], tls_fail_at; /* client allocation to fail, 1-based */
static uint32_t tls_refused;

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

time_t rp2_rtctime_seconds(time_t *timer) {
    (void)timer;
    return 1767225600; /* 2026-01-01, synthetic */
}

mbedtls_ms_time_t mbedtls_ms_time(void) { return (mbedtls_ms_time_t)rp2_rtctime_seconds(NULL) * 1000; }

/* ---- the TLS server peer ------------------------------------------------ */

#define HOST_ADDR PP_HTONL(LWIP_MAKEU32(10, 0, 0, 1))
#define PORT_TLS 443

static const unsigned char psk[16] = {0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17,
                                      0x18, 0x19, 0x1a, 0x1b, 0x1c, 0x1d, 0x1e, 0x1f};
static const char psk_id[] = "zn-test";
static const int suites[] = {MBEDTLS_TLS_PSK_WITH_AES_128_GCM_SHA256, 0};

static mbedtls_entropy_context entropy;
static mbedtls_ctr_drbg_context drbg;
static mbedtls_ssl_config conf[2];

static struct tcp_pcb *listener;
#define SRV_IN 8192
static struct {
    struct tcp_pcb *pcb;
    bool active, ready, fin, closed_notify, broken;
    int8_t err; /* err callback code */
    mbedtls_ssl_context ssl;
    uint8_t in[SRV_IN];
    size_t in_len;
    size_t feed_max; /* bytes per Mbed TLS recv call, 0: no limit */
    size_t send_max; /* bytes per tcp_write, 0: no limit */
    /* Echo state: bytes received and not yet written back. */
    uint8_t echo[16384];
    size_t echo_len;
    size_t echo_pending; /* length of a write that returned WANT, 0 if none */
    bool echo_on;
    uint8_t got[65536]; /* everything the server application read */
    size_t got_len;
    int last_ret;
} srv;

static void srv_forget(struct tcp_pcb *pcb) {
    tcp_arg(pcb, NULL);
    tcp_err(pcb, NULL);
    tcp_recv(pcb, NULL);
}

static void srv_err(void *arg, err_t err) {
    (void)arg;
    srv.pcb = NULL;
    srv.err = (int8_t)err;
}

static err_t srv_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)arg;
    (void)err;
    if (p == NULL) {
        srv.fin = true;
        return ERR_OK;
    }
    if (srv.in_len + p->tot_len > SRV_IN)
        return ERR_MEM; /* lwIP keeps it */
    pbuf_copy_partial(p, srv.in + srv.in_len, p->tot_len, 0);
    srv.in_len += p->tot_len;
    pbuf_free(p);
    (void)pcb;
    return ERR_OK;
}

static int srv_bio_send(void *ctx, const unsigned char *buf, size_t len) {
    (void)ctx;
    if (srv.pcb == NULL)
        return MBEDTLS_ERR_SSL_INTERNAL_ERROR;
    size_t n = tcp_sndbuf(srv.pcb);
    if (n > len)
        n = len;
    if (srv.send_max != 0 && n > srv.send_max)
        n = srv.send_max;
    if (n == 0 || tcp_write(srv.pcb, buf, (u16_t)n, TCP_WRITE_FLAG_COPY) != ERR_OK)
        return MBEDTLS_ERR_SSL_WANT_WRITE;
    tcp_output(srv.pcb);
    return (int)n;
}

static int srv_bio_recv(void *ctx, unsigned char *buf, size_t len) {
    (void)ctx;
    size_t n = srv.in_len < len ? srv.in_len : len;
    if (srv.feed_max != 0 && n > srv.feed_max)
        n = srv.feed_max;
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
    size_t feed = srv.feed_max, send = srv.send_max;
    memset(&srv, 0, sizeof srv);
    srv.feed_max = feed;
    srv.send_max = send;
    srv.active = true;
    srv.pcb = pcb;
    tcp_err(pcb, srv_err);
    tcp_recv(pcb, srv_recv);
    tcp_nagle_disable(pcb);
    int old = side;
    side = SIDE_SERVER;
    mbedtls_ssl_init(&srv.ssl);
    if (mbedtls_ssl_setup(&srv.ssl, &conf[SIDE_SERVER]) != 0)
        srv.broken = true;
    side = old;
    mbedtls_ssl_set_bio(&srv.ssl, NULL, srv_bio_send, srv_bio_recv, NULL);
    return ERR_OK;
}

/* One server turn: handshake, then read and (if echo_on) write back. */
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
        for (int k = 0; k < 8; k++) {
            unsigned char buf[1024];
            size_t room = sizeof srv.echo - srv.echo_len;
            if (room > sizeof buf)
                room = sizeof buf;
            if (room == 0)
                break;
            int r = mbedtls_ssl_read(&srv.ssl, buf, room);
            if (r > 0) {
                if (srv.got_len + (size_t)r <= sizeof srv.got)
                    memcpy(srv.got + srv.got_len, buf, (size_t)r);
                srv.got_len += (size_t)r;
                if (srv.echo_on) {
                    memcpy(srv.echo + srv.echo_len, buf, (size_t)r);
                    srv.echo_len += (size_t)r;
                }
                continue;
            }
            if (r == MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY)
                srv.closed_notify = true;
            else if (r != MBEDTLS_ERR_SSL_WANT_READ && r != MBEDTLS_ERR_SSL_WANT_WRITE) {
                srv.broken = true;
                srv.last_ret = r;
            }
            break;
        }
        while (srv.echo_len > 0 && !srv.broken) {
            size_t len = srv.echo_pending != 0 ? srv.echo_pending : srv.echo_len;
            if (len > 1000)
                len = 1000;
            int r = mbedtls_ssl_write(&srv.ssl, srv.echo, len);
            if (r > 0) {
                srv.echo_pending = 0;
                memmove(srv.echo, srv.echo + r, srv.echo_len - (size_t)r);
                srv.echo_len -= (size_t)r;
                continue;
            }
            if (r == MBEDTLS_ERR_SSL_WANT_READ || r == MBEDTLS_ERR_SSL_WANT_WRITE)
                srv.echo_pending = len;
            else {
                srv.broken = true;
                srv.last_ret = r;
            }
            break;
        }
    }
    side = old;
}

static void srv_close_notify(void) {
    int old = side;
    side = SIDE_SERVER;
    for (int guard = 0; guard < 1000; guard++) {
        int r = mbedtls_ssl_close_notify(&srv.ssl);
        if (r != MBEDTLS_ERR_SSL_WANT_WRITE)
            break;
        tick();
    }
    side = old;
}

static void srv_end(void) {
    if (srv.pcb != NULL) {
        struct tcp_pcb *p = srv.pcb;
        srv.pcb = NULL;
        srv_forget(p);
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

/* ---- the client --------------------------------------------------------- */

static void ignore(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    (void)index;
    (void)generation;
    (void)flags;
}

/* Readiness events, as the owner of the stream would see them: N31
 * READABLE (an edge) and LOST, and N32 WRITABLE wakes forwarded through
 * the rx hooks. A send the test forced to block wakes on the next tick. */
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
static mbedtls_ssl_context cssl;
static bool cssl_live;
static zn_tls_bio_t bio;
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

static zn_identity_t ident(uint16_t index) {
    zn_identity_t id = {.vm_epoch = 1, .generation = 3, .interface_epoch = 7,
                        .sequence = sequence++, .index = index, .slot = 2, .reserved = 0};
    return id;
}

static void client_free(void) {
    if (cssl_live) {
        int old = side;
        side = SIDE_CLIENT;
        mbedtls_ssl_free(&cssl);
        side = old;
        cssl_live = false;
    }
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

static void start(const char *name) {
    static bool ready;
    drain();
    current = name;
    printf("case %s\n", name);
    wire_head = wire_count = 0;
    split_first = split_piece = 0;
    srv.feed_max = srv.send_max = 0;
    lock_calls = lock_misuse = transport_unlocked = crypto_locked = alloc_locked = 0;
    tls_refused = 0;
    tls_allocs[0] = tls_allocs[1] = 0;
    lwip_calls = 0;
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

        side = SIDE_SERVER; /* shared setup: counted on the server side */
        mbedtls_entropy_init(&entropy);
        mbedtls_ctr_drbg_init(&drbg);
        mbedtls_ctr_drbg_seed(&drbg, mbedtls_entropy_func, &entropy,
                              (const unsigned char *)"zn-n35", 6);
        for (int s = 0; s < 2; s++) {
            mbedtls_ssl_config_init(&conf[s]);
            mbedtls_ssl_config_defaults(&conf[s],
                                        s == SIDE_CLIENT ? MBEDTLS_SSL_IS_CLIENT
                                                         : MBEDTLS_SSL_IS_SERVER,
                                        MBEDTLS_SSL_TRANSPORT_STREAM, MBEDTLS_SSL_PRESET_DEFAULT);
            mbedtls_ssl_conf_rng(&conf[s], mbedtls_ctr_drbg_random, &drbg);
            mbedtls_ssl_conf_ciphersuites(&conf[s], suites);
            mbedtls_ssl_conf_psk(&conf[s], psk, sizeof psk, (const unsigned char *)psk_id,
                                 sizeof psk_id - 1);
        }
        ready = true;
    }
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

static bool no_leak(void) {
    if (live_heap != base_heap || live_pool != base_pool || live_tcp != base_tcp ||
        live_tls[SIDE_CLIENT] != 0) {
        printf("     live heap %d (start %d), pool %d (start %d), tcp %d (start %d), "
               "client tls %d\n",
               live_heap, base_heap, live_pool, base_pool, live_tcp, base_tcp,
               live_tls[SIDE_CLIENT]);
        return false;
    }
    return true;
}

/* The lock rules held throughout. */
static bool lock_rules(void) {
    if (lock_depth != 0 || lock_misuse != 0 || transport_unlocked != 0 || crypto_locked != 0 ||
        alloc_locked != 0) {
        printf("     lock depth %d misuse %u transport unlocked %u crypto locked %u "
               "alloc locked %u\n",
               lock_depth, lock_misuse, transport_unlocked, crypto_locked, alloc_locked);
        return false;
    }
    return lock_calls > 0;
}

static void finish(void) { printf("ok   %s\n", current); }

/* Connects, adopts and sets up a client context and its bio. 0 on success,
 * else the Mbed TLS setup result or -1. */
static int open_tls(uint16_t index) {
    cid = ident(index);
    if (zn_tcp_connect_start(&table, &cid, cid.interface_epoch, HOST_ADDR, PORT_TLS, now_ms,
                             5000) != ZN_STATUS_OK)
        return -1;
    pump();
    if (!srv.active || zn_tcp_rx_adopt(&rx, &table, &cid) != ZN_STATUS_OK)
        return -1;
    zn_tcp_tx_init(&tx);
    side = SIDE_CLIENT;
    mbedtls_ssl_init(&cssl);
    cssl_live = true;
    int r = mbedtls_ssl_setup(&cssl, &conf[SIDE_CLIENT]);
    side = SIDE_SERVER;
    if (r != 0)
        return r;
    if (zn_tls_bio_init(&bio, &cssl, &rx, &tx, &cid, &port_lock) != ZN_STATUS_OK)
        return -1;
    return 0;
}

/* Client calls run on the client side of the allocator. */
static zn_status_t c_handshake(void) {
    side = SIDE_CLIENT;
    zn_status_t st = zn_tls_bio_handshake(&bio);
    side = SIDE_SERVER;
    return st;
}
static zn_status_t c_write(const void *buf, size_t len, size_t *w) {
    side = SIDE_CLIENT;
    zn_status_t st = zn_tls_bio_write(&bio, buf, len, w);
    side = SIDE_SERVER;
    return st;
}
static zn_status_t c_read(void *buf, size_t len, size_t *n) {
    side = SIDE_CLIENT;
    zn_status_t st = zn_tls_bio_read(&bio, buf, len, n);
    side = SIDE_SERVER;
    return st;
}
static zn_status_t c_close_notify(void) {
    side = SIDE_CLIENT;
    zn_status_t st = zn_tls_bio_close_notify(&bio);
    side = SIDE_SERVER;
    return st;
}

/* Drives the handshake to an end. Records the want sequence. */
static char wants[256];
static size_t nwants;
static zn_status_t handshake(void) {
    nwants = 0;
    for (int guard = 0; guard < 4000; guard++) {
        zn_status_t st = c_handshake();
        if (st != ZN_STATUS_WOULD_BLOCK)
            return st;
        char w = bio.want == ZN_TLS_BIO_WANT_READ ? 'R' : bio.want == ZN_TLS_BIO_WANT_WRITE ? 'W' : '?';
        if (nwants < sizeof wants - 1 && (nwants == 0 || wants[nwants - 1] != w))
            wants[nwants++] = w;
        wants[nwants] = 0;
        srv_step();
        tick();
    }
    return ZN_STATUS_WOULD_BLOCK;
}

static uint8_t pattern(uint32_t pos) { return (uint8_t)(pos * 7u + (pos >> 8) * 13u + 1u); }

/* Writes n pattern bytes from off through the bio, honouring the retry
 * rule; reads echoes into got. Returns false on a fatal status. */
static uint8_t cgot[65536];
static size_t cgot_len;
static bool exchange(uint32_t n, uint32_t chunk_seed, uint32_t *blocks_seen) {
    static uint8_t src[65536];
    for (uint32_t k = 0; k < n; k++)
        src[k] = pattern(k);
    size_t off = 0, pend = 0;
    cgot_len = 0;
    uint32_t s = chunk_seed;
    for (int guard = 0; guard < 200000 && (off < n || cgot_len < n); guard++) {
        if (off < n) {
            size_t len = pend;
            if (len == 0) {
                s = s * 1103515245u + 12345u;
                len = 1 + (s >> 8) % 3000;
                if (len > n - off)
                    len = n - off;
            }
            size_t w = 0;
            zn_status_t st = c_write(src + off, len, &w);
            if (st == ZN_STATUS_OK) {
                if (w == 0 || w > len)
                    return false;
                off += w;
                pend = 0;
            } else if (st == ZN_STATUS_WOULD_BLOCK) {
                pend = len;
                if (blocks_seen)
                    (*blocks_seen)++;
            } else {
                printf("     write status %d tls %d\n", (int)st, bio.tls_err);
                return false;
            }
        }
        size_t r = 0;
        zn_status_t st = c_read(cgot + cgot_len, sizeof cgot - cgot_len, &r);
        if (st == ZN_STATUS_OK) {
            if (r == 0)
                return false;
            cgot_len += r;
        } else if (st != ZN_STATUS_WOULD_BLOCK && st != ZN_STATUS_BUSY) {
            printf("     read status %d tls %d\n", (int)st, bio.tls_err);
            return false;
        }
        srv_step();
        tick();
    }
    if (cgot_len != n || off != n) {
        printf("     want %d hold %d pending %d plen %zu wblocks %u rblocks %u refused %u\n", bio.want, bio.hold, bio.pending, bio.pending_len, bio.write_blocks, bio.read_blocks, bio.refused);
        printf("     exchange: off %zu got %zu of %u, srv got %zu broken %d ret %d echo %zu in %zu\n", off, cgot_len, n, srv.got_len, srv.broken, srv.last_ret, srv.echo_len, srv.in_len);
        { struct tcp_pcb *cp = __real_zn_tcp_rx_pcb(&rx, &cid); printf("     client pcb %p state %d sndbuf %u queuelen %u unsent %p unacked %p wire %u srvpcb %p srvstate %d rcvwnd %u\n", (void *)cp, cp ? (int)cp->state : -1, cp ? tcp_sndbuf(cp) : 0, cp ? cp->snd_queuelen : 0, cp ? (void *)cp->unsent : NULL, cp ? (void *)cp->unacked : NULL, wire_count, (void *)srv.pcb, srv.pcb ? (int)srv.pcb->state : -1, srv.pcb ? srv.pcb->rcv_wnd : 0); }
        return false;
    }
    for (uint32_t k = 0; k < n; k++)
        if (cgot[k] != pattern(k))
            return false;
    return true;
}

/* Graceful close through N33. */
static void close_stream(void) {
    zn_tcp_close_stream(&cl, &rx, &cid, now_ms, 1000);
}

/* ---- cases -------------------------------------------------------------- */

static void case_args(void) {
    start("arguments and callbacks outside a call");
    CHECK(open_tls(1) == 0);
    zn_tls_bio_t b;
    zn_tls_bio_lock_t nolock = {NULL, fake_unlock, NULL};
    CHECK(zn_tls_bio_init(NULL, &cssl, &rx, &tx, &cid, &port_lock) == ZN_STATUS_INVALID);
    CHECK(zn_tls_bio_init(&b, NULL, &rx, &tx, &cid, &port_lock) == ZN_STATUS_INVALID);
    CHECK(zn_tls_bio_init(&b, &cssl, NULL, &tx, &cid, &port_lock) == ZN_STATUS_INVALID);
    CHECK(zn_tls_bio_init(&b, &cssl, &rx, NULL, &cid, &port_lock) == ZN_STATUS_INVALID);
    CHECK(zn_tls_bio_init(&b, &cssl, &rx, &tx, NULL, &port_lock) == ZN_STATUS_INVALID);
    CHECK(zn_tls_bio_init(&b, &cssl, &rx, &tx, &cid, NULL) == ZN_STATUS_INVALID);
    CHECK(zn_tls_bio_init(&b, &cssl, &rx, &tx, &cid, &nolock) == ZN_STATUS_INVALID);
    size_t n = 1;
    uint8_t buf[4];
    CHECK(zn_tls_bio_handshake(NULL) == ZN_STATUS_INVALID);
    CHECK(zn_tls_bio_close_notify(NULL) == ZN_STATUS_INVALID);
    CHECK(zn_tls_bio_write(&bio, NULL, 1, &n) == ZN_STATUS_INVALID && n == 0);
    CHECK(zn_tls_bio_write(&bio, buf, 1, NULL) == ZN_STATUS_INVALID);
    n = 1;
    CHECK(zn_tls_bio_read(&bio, NULL, 1, &n) == ZN_STATUS_INVALID && n == 0);
    CHECK(zn_tls_bio_read(&bio, buf, 1, NULL) == ZN_STATUS_INVALID);
    /* Mbed TLS (or anyone) calling the callbacks outside a bio call. */
    uint32_t before = lock_calls;
    CHECK(zn_tls_bio_send(&bio, buf, 1) == MBEDTLS_ERR_SSL_INTERNAL_ERROR);
    CHECK(zn_tls_bio_recv(&bio, buf, 1) == MBEDTLS_ERR_SSL_INTERNAL_ERROR);
    CHECK(zn_tls_bio_send(NULL, buf, 1) == MBEDTLS_ERR_SSL_INTERNAL_ERROR);
    CHECK(bio.refused == 2 && lock_calls == before);
    CHECK(bio.failed == ZN_STATUS_OK);
    close_stream();
    drain();
    CHECK(no_leak());
    finish();
}

static void case_echo(void) {
    start("handshake and echo with the lock released around crypto");
    CHECK(open_tls(2) == 0);
    srv.echo_on = true;
    CHECK(handshake() == ZN_STATUS_OK);
    CHECK(srv.ready && !srv.broken);
    CHECK(mbedtls_ssl_is_handshake_over(&cssl));
    CHECK(exchange(20000, 11, NULL));
    CHECK(srv.got_len == 20000);
    CHECK(lock_rules());
    CHECK(bio.refused == 0 && bio.failed == ZN_STATUS_OK && bio.transport == ZN_STATUS_OK);
    /* Records are at most 4096 bytes of content in the pinned build. */
    static uint8_t big[9000];
    size_t w = 0;
    CHECK(c_write(big, sizeof big, &w) == ZN_STATUS_OK && w == 4096);
    close_stream();
    CHECK(cl.closed == 1);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_partial(void) {
    start("partial records in both directions");
    split_first = 60;
    split_piece = 60; /* at most 16 pool pbufs per frame */
    srv.feed_max = 3;
    srv.send_max = 5;
    CHECK(open_tls(3) == 0);
    srv.echo_on = true;
    CHECK(handshake() == ZN_STATUS_OK);
    tx_cap = 9; /* N32 takes at most 9 bytes per send: short writes */
    CHECK(exchange(6000, 23, NULL));
    CHECK(bio.short_writes > 100 && bio.short_reads > 100 && bio.read_blocks > 10);
    CHECK(lock_rules());
    /* One record sent three bytes per TCP segment: the client sees it
     * arrive in pieces over many WANT_READ results. */
    srv.echo_on = false;
    srv.send_max = 3;
    uint8_t msg[300];
    for (unsigned i = 0; i < sizeof msg; i++)
        msg[i] = (uint8_t)(i * 3);
    memcpy(srv.echo, msg, sizeof msg); /* the server writes it in srv_step */
    srv.echo_len = sizeof msg;
    uint8_t got[400];
    size_t have = 0;
    uint32_t blocks = 0;
    for (int guard = 0; guard < 30000 && have < sizeof msg; guard++) {
        size_t n = 0;
        zn_status_t st = c_read(got + have, sizeof got - have, &n);
        if (st == ZN_STATUS_WOULD_BLOCK) {
            CHECK(bio.want == ZN_TLS_BIO_WANT_READ);
            blocks++;
        } else {
            CHECK(st == ZN_STATUS_OK && n > 0);
            have += n;
        }
        srv_step();
        tick();
    }
    CHECK(have == sizeof msg && memcmp(got, msg, sizeof msg) == 0);
    CHECK(blocks > 50);
    close_stream();
    drain();
    CHECK(no_leak());
    finish();
}

static void case_want(void) {
    start("WANT direction changes during the handshake");
    CHECK(open_tls(4) == 0);
    srv.echo_on = true;
    /* The ClientHello cannot leave: a read waits to write. */
    force_tx_block = 1;
    uint8_t buf[16];
    size_t n = 7;
    CHECK(c_read(buf, sizeof buf, &n) == ZN_STATUS_WOULD_BLOCK && n == 0);
    CHECK(bio.want == ZN_TLS_BIO_WANT_WRITE);
    /* The read holds the context while the ClientHello waits in Mbed TLS:
     * every other operation is BUSY, calls nothing and keeps want. */
    uint32_t calls0 = ssl_calls, refused0 = bio.refused;
    size_t w = 9;
    const char hello[] = "hello over tls";
    CHECK(c_write(hello, sizeof hello, &w) == ZN_STATUS_BUSY && w == 0);
    CHECK(c_handshake() == ZN_STATUS_BUSY);
    CHECK(c_close_notify() == ZN_STATUS_BUSY);
    CHECK(ssl_calls == calls0 && bio.refused == refused0 + 3);
    CHECK(bio.want == ZN_TLS_BIO_WANT_WRITE && bio.hold == ZN_TLS_BIO_OP_READ);
    /* The read again: the ClientHello leaves, then it waits to read and
     * holds nothing. */
    CHECK(c_read(buf, sizeof buf, &n) == ZN_STATUS_WOULD_BLOCK && n == 0);
    CHECK(bio.want == ZN_TLS_BIO_WANT_READ && bio.hold == ZN_TLS_BIO_OP_NONE);
    /* With no answer yet a write waits to read. */
    CHECK(c_write(hello, sizeof hello, &w) == ZN_STATUS_WOULD_BLOCK && w == 0);
    CHECK(bio.want == ZN_TLS_BIO_WANT_READ);
    CHECK(bio.pending == 1);
    /* The handshake alternates: block every client flight once. */
    for (int guard = 0; guard < 4000; guard++) {
        zn_status_t st = c_write(hello, sizeof hello, &w);
        if (st == ZN_STATUS_OK)
            break;
        CHECK(st == ZN_STATUS_WOULD_BLOCK);
        if (bio.want == ZN_TLS_BIO_WANT_READ && wire_count == 0)
            force_tx_block = 1; /* the next flight blocks first */
        char c = bio.want == ZN_TLS_BIO_WANT_READ ? 'R' : 'W';
        if (nwants < sizeof wants - 1 && (nwants == 0 || wants[nwants - 1] != c))
            wants[nwants++] = c;
        wants[nwants] = 0;
        srv_step();
        tick();
    }
    CHECK(w == sizeof hello && bio.pending == 0);
    CHECK(strstr(wants, "RWR") != NULL || strstr(wants, "WRW") != NULL);
    for (int guard = 0; guard < 200 && srv.got_len < sizeof hello; guard++) {
        srv_step();
        tick();
    }
    CHECK(srv.got_len == sizeof hello && memcmp(srv.got, hello, sizeof hello) == 0);
    CHECK(lock_rules());
    close_stream();
    drain();
    CHECK(no_leak());
    finish();
}

static void case_retry(void) {
    start("same-argument write retry and no duplicate bytes");
    CHECK(open_tls(5) == 0);
    CHECK(handshake() == ZN_STATUS_OK);
    static uint8_t a[2000], b2[2000];
    for (unsigned i = 0; i < sizeof a; i++) {
        a[i] = pattern(i);
        b2[i] = (uint8_t)~a[i];
    }
    /* The record is built, then the transport refuses it. */
    force_tx_block = 1;
    size_t w = 5;
    CHECK(c_write(a, 1500, &w) == ZN_STATUS_WOULD_BLOCK && w == 0);
    CHECK(bio.want == ZN_TLS_BIO_WANT_WRITE && bio.pending == 1);
    uint32_t calls = ssl_calls;
    /* Other arguments are refused without reaching Mbed TLS, which would
     * flush the old record and report 1499 or 2000 bytes written. */
    CHECK(c_write(b2, 1500, &w) == ZN_STATUS_BUSY && w == 0);
    CHECK(c_write(a, 1499, &w) == ZN_STATUS_BUSY);
    CHECK(c_write(a, 2000, &w) == ZN_STATUS_BUSY);
    CHECK(c_write(a + 1, 1500, &w) == ZN_STATUS_BUSY);
    CHECK(ssl_calls == calls && bio.refused == 4);
    /* A handshake or close_notify would let Mbed TLS flush the record in
     * place of its own output: BUSY. A read runs, with sends refused. */
    CHECK(c_handshake() == ZN_STATUS_BUSY);
    CHECK(c_close_notify() == ZN_STATUS_BUSY);
    CHECK(ssl_calls == calls && bio.refused == 6);
    CHECK(bio.pending == 1 && bio.want == ZN_TLS_BIO_WANT_WRITE);
    size_t n = 1;
    uint8_t rb[16];
    CHECK(c_read(rb, sizeof rb, &n) == ZN_STATUS_WOULD_BLOCK && n == 0);
    CHECK(bio.want == ZN_TLS_BIO_WANT_READ && bio.hold == ZN_TLS_BIO_OP_WRITE);
    /* The read left want READ; a refused call reports the holder's
     * direction again, whatever came before it. */
    CHECK(bio.hold_want == ZN_TLS_BIO_WANT_WRITE);
    CHECK(c_close_notify() == ZN_STATUS_BUSY && bio.want == ZN_TLS_BIO_WANT_WRITE);
    CHECK(c_read(rb, sizeof rb, &n) == ZN_STATUS_WOULD_BLOCK && bio.want == ZN_TLS_BIO_WANT_READ);
    CHECK(c_write(b2, 1500, &w) == ZN_STATUS_BUSY && bio.want == ZN_TLS_BIO_WANT_WRITE);
    CHECK(c_read(rb, sizeof rb, &n) == ZN_STATUS_WOULD_BLOCK && bio.want == ZN_TLS_BIO_WANT_READ);
    CHECK(c_handshake() == ZN_STATUS_BUSY && bio.want == ZN_TLS_BIO_WANT_WRITE);
    CHECK(bio.hold == ZN_TLS_BIO_OP_WRITE && bio.pending == 1);
    /* Peer bytes arrive while the write waits: the read returns them. */
    memcpy(srv.echo, "peer bytes", 10);
    srv.echo_len = 10;
    srv_step();
    tick();
    tick();
    CHECK(c_read(rb, sizeof rb, &n) == ZN_STATUS_OK && n == 10 && memcmp(rb, "peer bytes", 10) == 0);
    CHECK(bio.hold == ZN_TLS_BIO_OP_WRITE && bio.pending == 1 && bio.quiet_sends == 0);
    CHECK(bio.want == ZN_TLS_BIO_WANT_WRITE && bio.hold_want == ZN_TLS_BIO_WANT_WRITE);
    /* The same arguments finish the write. */
    CHECK(c_write(a, 1500, &w) == ZN_STATUS_OK && w == 1500 && bio.pending == 0);
    CHECK(bio.hold == ZN_TLS_BIO_OP_NONE && bio.hold_want == ZN_TLS_BIO_WANT_NONE);
    /* Real backpressure: the peer stops reading and N32's buffer fills. */
    srv.feed_max = 0;
    uint32_t off = 1500, blocks = 0;
    static uint8_t stream[40000];
    for (unsigned i = 0; i < sizeof stream; i++)
        stream[i] = pattern(i);
    memcpy(stream, a, 1500);
    /* Do not pump: no ACKs, the window and send buffer run out. */
    zn_status_t st = ZN_STATUS_OK;
    while (off < 30000) {
        st = c_write(stream + off, 30000 - off < 1000 ? 30000 - off : 1000, &w);
        if (st != ZN_STATUS_OK)
            break;
        off += (uint32_t)w;
    }
    CHECK(st == ZN_STATUS_WOULD_BLOCK && bio.want == ZN_TLS_BIO_WANT_WRITE);
    CHECK(bio.write_blocks >= 2);
    for (int guard = 0; guard < 20000 && off < 30000; guard++) {
        st = c_write(stream + off, 30000 - off < 1000 ? 30000 - off : 1000, &w);
        if (st == ZN_STATUS_OK)
            off += (uint32_t)w;
        else {
            CHECK(st == ZN_STATUS_WOULD_BLOCK);
            blocks++;
            srv_step();
            tick();
        }
    }
    CHECK(off == 30000 && blocks > 0);
    for (int guard = 0; guard < 4000 && srv.got_len < 30000; guard++) {
        srv_step();
        tick();
    }
    CHECK(srv.got_len == 30000 && memcmp(srv.got, stream, 30000) == 0);
    CHECK(lock_rules());
    close_stream();
    drain();
    CHECK(no_leak());
    finish();
}

static void case_lwip_alloc(void) {
    start("lwIP out of segments or pbufs is WANT_WRITE, then recovers");
    CHECK(open_tls(6) == 0);
    srv.echo_on = true;
    CHECK(handshake() == ZN_STATUS_OK);
    uint8_t msg[700];
    for (unsigned i = 0; i < sizeof msg; i++)
        msg[i] = pattern(i);
    /* Fail every lwIP allocation for one write: tcp_write gets ERR_MEM. */
    uint32_t mem_before = tx.mem;
    lwip_calls = 0;
    lwip_fail_at = 1;
    size_t w = 0;
    zn_status_t st = c_write(msg, sizeof msg, &w);
    lwip_fail_at = 0;
    CHECK(st == ZN_STATUS_WOULD_BLOCK && bio.want == ZN_TLS_BIO_WANT_WRITE);
    CHECK(tx.mem == mem_before + 1 && tx.armed == 1);
    CHECK(c_write(msg, sizeof msg, &w) == ZN_STATUS_OK && w == sizeof msg);
    for (int guard = 0; guard < 200 && srv.got_len < sizeof msg; guard++) {
        srv_step();
        tick();
    }
    CHECK(srv.got_len == sizeof msg && memcmp(srv.got, msg, sizeof msg) == 0);
    CHECK(lock_rules());
    close_stream();
    drain();
    CHECK(no_leak());
    finish();
}

static void case_tls_alloc(void) {
    start("Mbed TLS allocation failures at every client allocation");
    /* Count the client's allocations in a clean run first. */
    CHECK(open_tls(7) == 0);
    srv.echo_on = true;
    CHECK(handshake() == ZN_STATUS_OK);
    CHECK(exchange(500, 5, NULL));
    uint32_t total = tls_allocs[SIDE_CLIENT];
    CHECK(total >= 4);
    close_stream();
    drain();
    CHECK(no_leak());
    uint32_t no_space = 0, absorbed = 0, setup_fail = 0, survived = 0;
    for (uint32_t k = 1; k <= total + 1; k++) {
        start("Mbed TLS allocation failures at every client allocation");
        tls_allocs[SIDE_CLIENT] = 0;
        tls_fail_at = k;
        int r = open_tls(7);
        if (r != 0) {
            /* mbedtls_ssl_setup itself: N36's to report. */
            CHECK(r < 0 && tls_refused == 1); /* the setup alloc code, N36 reports it */
            setup_fail++;
            drain();
            CHECK(no_leak());
            continue;
        }
        srv.echo_on = true;
        zn_status_t st = handshake();
        if (st == ZN_STATUS_OK && exchange(500, 5, NULL)) {
            CHECK(k > total || tls_refused == 0);
            survived++;
        } else {
            CHECK(tls_refused == 1);

            /* NO_SPACE when Mbed TLS reports the allocation failure. Some
             * failures it absorbs and the handshake then fails on the peer
             * (a fatal alert): still fatal and sticky, IO. */
            zn_status_t f = bio.failed;
            CHECK(f == ZN_STATUS_NO_SPACE || (f == ZN_STATUS_IO && bio.tls_err != 0));
            if (f == ZN_STATUS_IO)
                absorbed++;
            else
                no_space++;
            CHECK(bio.tls_err != 0);
            /* Sticky: no further Mbed TLS call. */
            uint32_t calls = ssl_calls;
            size_t n = 0;
            uint8_t b[4];
            CHECK(c_handshake() == f);
            CHECK(c_write(b, 4, &n) == f);
            CHECK(c_read(b, 4, &n) == f);
            CHECK(c_close_notify() == f);
            CHECK(ssl_calls == calls);
            CHECK(bio.hold == ZN_TLS_BIO_OP_NONE && bio.hold_want == ZN_TLS_BIO_WANT_NONE);
        }
        CHECK(lock_depth == 0 && alloc_locked == 0 && crypto_locked == 0);
        zn_tcp_close_abort(&cl, &rx, &cid);
        drain();
        CHECK(no_leak());
    }
    CHECK(no_space >= 2 && setup_fail >= 1 && survived >= 1);
    printf("note %u client allocations: %u setup failures, %u NO_SPACE, %u absorbed (IO), "
           "%u survived\n", total,
           setup_fail, no_space, absorbed, survived);
    finish();
}

static void case_transport(void) {
    start("transport failures, EOF and close_notify");
    /* Peer close_notify: EOF, OK with zero bytes, as modtls. */
    CHECK(open_tls(8) == 0);
    CHECK(handshake() == ZN_STATUS_OK);
    srv_close_notify();
    uint8_t b[64];
    size_t n = 9;
    zn_status_t st = ZN_STATUS_WOULD_BLOCK;
    for (int guard = 0; guard < 100 && st == ZN_STATUS_WOULD_BLOCK; guard++) {
        st = c_read(b, sizeof b, &n);
        tick();
    }
    CHECK(st == ZN_STATUS_OK && n == 0 && bio.failed == ZN_STATUS_OK && bio.eof == ZN_TLS_BIO_EOF_NOTIFY);
    /* close_notify from the client reaches the server. */
    CHECK(c_close_notify() == ZN_STATUS_OK);
    for (int guard = 0; guard < 50 && !srv.closed_notify; guard++) {
        srv_step();
        tick();
    }
    CHECK(srv.closed_notify);
    close_stream();
    drain();
    CHECK(no_leak());

    /* Peer FIN without close_notify after the handshake: EOF, as the
     * pinned mbedtls_ssl_read and modtls report it, flagged as transport
     * EOF so a reader can tell it from close_notify. */
    start("transport failures, EOF and close_notify");
    CHECK(open_tls(9) == 0);
    CHECK(handshake() == ZN_STATUS_OK);
    srv_forget(srv.pcb);
    CHECK(tcp_close(srv.pcb) == ERR_OK);
    srv.pcb = NULL;
    st = ZN_STATUS_WOULD_BLOCK;
    for (int guard = 0; guard < 100 && st == ZN_STATUS_WOULD_BLOCK; guard++) {
        st = c_read(b, sizeof b, &n);
        tick();
    }
    CHECK(st == ZN_STATUS_OK && n == 0 && bio.eof == ZN_TLS_BIO_EOF_TRANSPORT);
    CHECK(bio.failed == ZN_STATUS_OK && bio.transport == ZN_STATUS_OK);
    CHECK(c_read(b, sizeof b, &n) == ZN_STATUS_OK && n == 0);
    close_stream();
    drain();
    CHECK(no_leak());

    /* Peer FIN during the handshake: CLOSED (CONN_EOF) and sticky. */
    start("transport failures, EOF and close_notify");
    CHECK(open_tls(9) == 0);
    CHECK(c_handshake() == ZN_STATUS_WOULD_BLOCK);
    /* The server reads the ClientHello and answers, then closes cleanly
     * (all input consumed, so lwIP sends a FIN, not a reset). */
    tick();
    srv_step();
    CHECK(srv.in_len == 0 && !srv.broken);
    srv_forget(srv.pcb);
    CHECK(tcp_close(srv.pcb) == ERR_OK);
    srv.pcb = NULL;
    st = ZN_STATUS_WOULD_BLOCK;
    for (int guard = 0; guard < 100 && st == ZN_STATUS_WOULD_BLOCK; guard++) {
        st = c_handshake();
        tick();
    }
    CHECK(st == ZN_STATUS_CLOSED && bio.tls_err == MBEDTLS_ERR_SSL_CONN_EOF);
    CHECK(bio.transport == ZN_STATUS_OK && bio.eof == ZN_TLS_BIO_EOF_TRANSPORT);
    uint32_t calls = ssl_calls;
    CHECK(c_read(b, sizeof b, &n) == ZN_STATUS_CLOSED && ssl_calls == calls);
    close_stream();
    drain();
    CHECK(no_leak());

    /* Peer reset: N31 reports the loss, the bio keeps the transport status. */
    start("transport failures, EOF and close_notify");
    CHECK(open_tls(10) == 0);
    CHECK(handshake() == ZN_STATUS_OK);
    srv_end();
    tick();
    st = c_read(b, sizeof b, &n);
    CHECK(st == ZN_STATUS_CLOSED && bio.transport == ZN_STATUS_CLOSED);
    CHECK(bio.tls_err == MBEDTLS_ERR_NET_CONN_RESET);
    CHECK(c_write(b, 4, &n) == ZN_STATUS_CLOSED);
    zn_tcp_close_abort(&cl, &rx, &cid);
    CHECK(cl.released == 1);
    drain();
    CHECK(no_leak());

    /* A write after the peer reset: the PCB is gone, CLOSED. */
    start("transport failures, EOF and close_notify");
    CHECK(open_tls(11) == 0);
    CHECK(handshake() == ZN_STATUS_OK);
    srv_end();
    tick();
    CHECK(c_write(b, 10, &n) == ZN_STATUS_CLOSED && bio.transport == ZN_STATUS_CLOSED);
    zn_tcp_close_abort(&cl, &rx, &cid);
    drain();
    CHECK(no_leak());

    /* The interface went away: N31 ended the stream, CANCELLED. */
    start("transport failures, EOF and close_notify");
    CHECK(open_tls(12) == 0);
    CHECK(handshake() == ZN_STATUS_OK);
    CHECK(zn_tcp_rx_interface(&rx, 8) == 1);
    CHECK(c_read(b, sizeof b, &n) == ZN_STATUS_CANCELLED);
    CHECK(bio.transport == ZN_STATUS_CANCELLED);
    zn_tcp_close_abort(&cl, &rx, &cid);
    drain();
    CHECK(no_leak());

    /* Closed through N33 first: the identity is stale. */
    start("transport failures, EOF and close_notify");
    CHECK(open_tls(13) == 0);
    CHECK(handshake() == ZN_STATUS_OK);
    close_stream();
    CHECK(c_read(b, sizeof b, &n) == ZN_STATUS_STALE);
    CHECK(c_write(b, 4, &n) == ZN_STATUS_STALE);
    CHECK(lock_rules());
    drain();
    CHECK(no_leak());
    finish();
}

static void case_close(void) {
    start("close_notify is sent once and never consumed by a write");
    CHECK(open_tls(14) == 0);
    /* Before the handshake Mbed TLS would send nothing: refused. */
    uint32_t calls = ssl_calls;
    CHECK(c_close_notify() == ZN_STATUS_INVALID && ssl_calls == calls);
    CHECK(handshake() == ZN_STATUS_OK);

    /* A blocked write, then close_notify: BUSY until the write finished,
     * so the record is not flushed in place of the alert. */
    static uint8_t a[1500];
    for (unsigned i = 0; i < sizeof a; i++)
        a[i] = pattern(i);
    force_tx_block = 1;
    size_t w = 0;
    CHECK(c_write(a, sizeof a, &w) == ZN_STATUS_WOULD_BLOCK);
    CHECK(c_close_notify() == ZN_STATUS_BUSY && bio.closing == 0);
    CHECK(c_write(a, sizeof a, &w) == ZN_STATUS_OK && w == sizeof a);

    /* The alert itself blocks: the close holds the context. */
    force_tx_block = 1;
    CHECK(c_close_notify() == ZN_STATUS_WOULD_BLOCK);
    CHECK(bio.want == ZN_TLS_BIO_WANT_WRITE && bio.hold == ZN_TLS_BIO_OP_CLOSE);
    uint8_t rb[8];
    size_t n = 0;
    CHECK(c_read(rb, sizeof rb, &n) == ZN_STATUS_WOULD_BLOCK && bio.hold == ZN_TLS_BIO_OP_CLOSE);
    calls = ssl_calls;
    CHECK(c_handshake() == ZN_STATUS_BUSY);
    CHECK(c_write(a, sizeof a, &w) == ZN_STATUS_CLOSED && w == 0);
    CHECK(ssl_calls == calls);
    /* The retry flushes the alert built before; later calls send nothing. */
    CHECK(c_close_notify() == ZN_STATUS_OK && bio.closing == 2);
    uint32_t out = bio.bytes_out;
    calls = ssl_calls;
    CHECK(c_close_notify() == ZN_STATUS_OK && ssl_calls == calls && bio.bytes_out == out);
    CHECK(c_write(a, 1, &w) == ZN_STATUS_CLOSED && ssl_calls == calls);
    for (int guard = 0; guard < 8000 && !srv.closed_notify; guard++) {
        srv_step();
        tick();
    }
    /* The peer read the 1500 bytes once, then exactly the alert. */
    CHECK(srv.closed_notify && !srv.broken);
    CHECK(srv.got_len == sizeof a && memcmp(srv.got, a, sizeof a) == 0);
    CHECK(srv.in_len == 0);
    /* The peer answers with its own close_notify; reads still work. */
    srv.closed_notify = false;
    srv_close_notify();
    zn_status_t st = ZN_STATUS_WOULD_BLOCK;
    for (int guard = 0; guard < 100 && st == ZN_STATUS_WOULD_BLOCK; guard++) {
        st = c_read(rb, sizeof rb, &n);
        tick();
    }
    CHECK(st == ZN_STATUS_OK && n == 0 && bio.eof == ZN_TLS_BIO_EOF_NOTIFY);
    CHECK(lock_rules());
    close_stream();
    drain();
    CHECK(no_leak());
    finish();
}

/* The peer sends a TLS 1.2 HelloRequest record. The pinned configuration
 * has no renegotiation, so the test writes the record through Mbed TLS's
 * internal record layer (test only; tls_bio.c uses no internals). */
static void srv_hello_request(void) {
    int old = side;
    side = SIDE_SERVER;
    srv.ssl.out_msgtype = MBEDTLS_SSL_MSG_HANDSHAKE;
    srv.ssl.out_msglen = 4;
    srv.ssl.out_msg[0] = MBEDTLS_SSL_HS_HELLO_REQUEST;
    srv.ssl.out_msg[1] = srv.ssl.out_msg[2] = srv.ssl.out_msg[3] = 0;
    int r = mbedtls_ssl_write_record(&srv.ssl, 1);
    for (int guard = 0; guard < 100 && r == MBEDTLS_ERR_SSL_WANT_WRITE; guard++) {
        tick();
        r = mbedtls_ssl_flush_output(&srv.ssl);
    }
    if (r != 0) {
        srv.broken = true;
        srv.last_ret = r;
    }
    side = old;
}

static void case_hello_request(void) {
    start("a HelloRequest read while a write waits sends nothing");
    CHECK(open_tls(13) == 0);
    CHECK(handshake() == ZN_STATUS_OK);
    /* Without a held operation the read answers with the warning alert. */
    srv_hello_request();
    CHECK(!srv.broken);
    tick();
    uint32_t out = bio.bytes_out;
    uint8_t rb[16];
    size_t n = 0;
    CHECK(c_read(rb, sizeof rb, &n) == ZN_STATUS_WOULD_BLOCK);
    CHECK(bio.bytes_out > out && bio.quiet_sends == 0);
    srv_step();
    tick();
    /* Now a write waits with its record built. */
    static uint8_t a[1000];
    for (unsigned i = 0; i < sizeof a; i++)
        a[i] = pattern(i);
    force_tx_block = 1;
    size_t w = 0;
    CHECK(c_write(a, sizeof a, &w) == ZN_STATUS_WOULD_BLOCK && bio.hold == ZN_TLS_BIO_OP_WRITE);
    srv_hello_request();
    CHECK(!srv.broken);
    tick();
    /* The read would flush the record in place of its alert: it sends
     * nothing and returns BUSY, the write keeps its direction. */
    out = bio.bytes_out;
    CHECK(c_read(rb, sizeof rb, &n) == ZN_STATUS_BUSY && n == 0);
    CHECK(bio.quiet_sends == 1 && bio.bytes_out == out);
    CHECK(bio.want == ZN_TLS_BIO_WANT_WRITE && bio.hold == ZN_TLS_BIO_OP_WRITE);
    /* The write finishes with exactly its bytes. */
    CHECK(c_write(a, sizeof a, &w) == ZN_STATUS_OK && w == sizeof a);
    CHECK(bio.hold == ZN_TLS_BIO_OP_NONE && bio.pending == 0);
    for (int guard = 0; guard < 200 && srv.got_len < sizeof a; guard++) {
        CHECK(c_read(rb, sizeof rb, &n) == ZN_STATUS_WOULD_BLOCK);
        srv_step();
        tick();
    }
    for (int guard = 0; guard < 50; guard++) {
        srv_step();
        tick();
    }
    CHECK(!srv.broken && srv.got_len == sizeof a && memcmp(srv.got, a, sizeof a) == 0);
    CHECK(bio.failed == ZN_STATUS_OK && lock_rules());
    close_stream();
    drain();
    CHECK(no_leak());
    finish();
}

/* An owner that calls the bio only on readiness events, never blindly:
 * writes msg once and reads its echo. Each activation runs the read side
 * and the write side until both block. BUSY means "call the holder now"
 * (its readiness may already have been consumed), so the other side runs
 * at once. After both block the owner waits for want or hold_want. */
static uint32_t ev_calls, ev_busy, ev_activations;
static bool ev_drive(const uint8_t *msg, size_t L, bool write_first) {
    static uint8_t in[8192];
    size_t off = 0, got = 0, pend = 0;
    uint32_t mask = EV_R | EV_W;
    bool now = true;
    ev = 0;
    for (int t = 0; t < 30000 && !(off == L && got == L); t++) {
        if (now || (ev & mask)) {
            ev &= ~mask;
            now = false;
            ev_activations++;
            bool rstop = false, wstop = false;
            uint8_t rdir = 0, wdir = 0;
            for (int k = 0; k < 64 && !(rstop && wstop); k++) {
                for (int side = 0; side < 2; side++) {
                    bool do_write = (side == 0) == write_first;
                    if (do_write && !wstop) {
                        if (off == L && bio.hold != ZN_TLS_BIO_OP_WRITE) {
                            wstop = true;
                            continue;
                        }
                        size_t len = pend ? pend : (L - off < 1200 ? L - off : 1200);
                        size_t w = 0;
                        zn_status_t st = c_write(msg + off, len, &w);
                        ev_calls++;
                        if (st == ZN_STATUS_OK) {
                            off += w;
                            pend = 0;
                            rstop = false; /* progress: let the read run again */
                        } else if (st == ZN_STATUS_WOULD_BLOCK) {
                            pend = len;
                            wstop = true;
                            wdir = bio.want;
                        } else if (st == ZN_STATUS_BUSY) {
                            ev_busy++;
                            wstop = true;
                            rstop = false; /* the holder is the read: now */
                        } else {
                            printf("     ev write %d\n", (int)st);
                            return false;
                        }
                    } else if (!do_write && !rstop) {
                        size_t n = 0;
                        zn_status_t st = c_read(in, sizeof in, &n);
                        ev_calls++;
                        if (st == ZN_STATUS_OK && n > 0) {
                            if (got + n > L || memcmp(in, msg + got, n) != 0) {
                                printf("     ev mismatch at %zu\n", got);
                                return false;
                            }
                            got += n;
                            wstop = false;
                        } else if (st == ZN_STATUS_WOULD_BLOCK) {
                            rstop = true;
                            rdir = bio.want;
                        } else if (st == ZN_STATUS_BUSY) {
                            ev_busy++;
                            rstop = true;
                            wstop = false; /* the holder is the write: now */
                        } else {
                            printf("     ev read %d n %zu\n", (int)st, n);
                            return false;
                        }
                    }
                }
            }
            /* Wait for what each side and the holder last asked for. */
            mask = 0;
            if (rdir == ZN_TLS_BIO_WANT_READ || wdir == ZN_TLS_BIO_WANT_READ ||
                bio.hold_want == ZN_TLS_BIO_WANT_READ)
                mask |= EV_R;
            if (rdir == ZN_TLS_BIO_WANT_WRITE || wdir == ZN_TLS_BIO_WANT_WRITE ||
                bio.hold_want == ZN_TLS_BIO_WANT_WRITE)
                mask |= EV_W;
            if (off < L && bio.hold == ZN_TLS_BIO_OP_NONE)
                mask |= EV_W; /* more to write */
        }
        srv_step();
        tick();
    }
    if (off != L || got != L)
        printf("     ev stalled: off %zu got %zu hold %d want %d hold_want %d\n", off, got,
               bio.hold, bio.want, bio.hold_want);
    return off == L && got == L;
}

static void case_handshake_hold(void) {
    start("a read beside a holder leaves the handshake to the holder");
    /* The review's sequence: a write starts the handshake and waits to read. */
    CHECK(open_tls(12) == 0);
    srv.echo_on = true;
    const char hello[] = "hello before the handshake";
    size_t w = 0;
    CHECK(c_write(hello, sizeof hello, &w) == ZN_STATUS_WOULD_BLOCK);
    CHECK(bio.hold == ZN_TLS_BIO_OP_WRITE && bio.hold_want == ZN_TLS_BIO_WANT_READ);
    tick();
    srv_step();
    tick();
    zn_tcp_rx_info_t info;
    CHECK(__real_zn_tcp_rx_info(&rx, &cid, &info) == ZN_STATUS_OK && info.queued > 0);
    uint32_t queued = info.queued, calls = ssl_calls, out = bio.bytes_out;
    uint8_t rb[64];
    size_t n = 9;
    CHECK(c_read(rb, sizeof rb, &n) == ZN_STATUS_BUSY && n == 0);
    CHECK(bio.want == ZN_TLS_BIO_WANT_READ && ssl_calls == calls && bio.bytes_out == out);
    CHECK(__real_zn_tcp_rx_info(&rx, &cid, &info) == ZN_STATUS_OK && info.queued == queued);
    /* The holder, called at once, takes the flight and sends ours. */
    for (int guard = 0; guard < 8000 && w == 0; guard++) {
        zn_status_t st = c_write(hello, sizeof hello, &w);
        CHECK(st == ZN_STATUS_OK || st == ZN_STATUS_WOULD_BLOCK);
        srv_step();
        tick();
    }
    CHECK(w == sizeof hello && bio.bytes_out > out && mbedtls_ssl_is_handshake_over(&cssl));
    /* The other direction: a read holds (its ClientHello is blocked). */
    close_stream();
    drain();
    CHECK(no_leak());
    start("a read beside a holder leaves the handshake to the holder");
    CHECK(open_tls(12) == 0);
    force_tx_block = 1;
    CHECK(c_read(rb, sizeof rb, &n) == ZN_STATUS_WOULD_BLOCK);
    CHECK(bio.hold == ZN_TLS_BIO_OP_READ && bio.hold_want == ZN_TLS_BIO_WANT_WRITE);
    calls = ssl_calls;
    CHECK(c_write(hello, sizeof hello, &w) == ZN_STATUS_BUSY && bio.want == ZN_TLS_BIO_WANT_WRITE);
    CHECK(c_handshake() == ZN_STATUS_BUSY && c_close_notify() == ZN_STATUS_BUSY);
    CHECK(ssl_calls == calls);
    close_stream();
    drain();
    CHECK(no_leak());

    /* Event-driven owners: both orders, with no, one and two forced send
     * blocks across the handshake, and a lossy split network. */
    static uint8_t msg[3000];
    for (unsigned i = 0; i < sizeof msg; i++)
        msg[i] = pattern(i + 5);
    uint32_t runs = 0, busy = 0;
    for (int order = 0; order < 2; order++) {
        for (uint32_t forced = 0; forced < 3; forced++) {
            start("a read beside a holder leaves the handshake to the holder");
            CHECK(open_tls(12) == 0);
            srv.echo_on = true;
            force_tx_block = forced;
            ev_calls = ev_busy = ev_activations = 0;
            CHECK(ev_drive(msg, sizeof msg, order == 0));
            CHECK(mbedtls_ssl_is_handshake_over(&cssl));
            /* Only on events: bounded calls per activation. */
            CHECK(ev_calls <= ev_activations * 8);
            busy += ev_busy;
            runs++;
            CHECK(lock_rules());
            close_stream();
            drain();
            CHECK(no_leak());
        }
    }
    CHECK(busy > 0);
    printf("note event-driven: %u runs, %u BUSY answered by the holder, 0 stalls\n", runs, busy);
    finish();
}

static void case_random(void) {
    start("random splits, blocks and lengths");
    uint32_t total = 0, blocks = 0;
    for (uint32_t seed = 1; seed <= 8; seed++) {
        start("random splits, blocks and lengths");
        rand_state = seed * 7919u;
        split_first = (harness_rand() % 2) ? 40 + harness_rand() % 40 : 0;
        split_piece = 60 + harness_rand() % 200;
        srv.feed_max = harness_rand() % 3 == 0 ? 1 + harness_rand() % 50 : 0;
        srv.send_max = harness_rand() % 3 == 0 ? 1 + harness_rand() % 600 : 0;
        tx_cap = harness_rand() % 2 ? 1 + harness_rand() % 900 : 0;
        CHECK(open_tls((uint16_t)(14 + seed)) == 0);
        srv.echo_on = true;
        force_tx_block = harness_rand() % 3;
        CHECK(handshake() == ZN_STATUS_OK);
        uint32_t n = 2000 + harness_rand() % 12000;
        force_tx_block = harness_rand() % 4;
        CHECK(exchange(n, seed, &blocks));
        total += n;
        CHECK(lock_rules());
        close_stream();
        drain();
        CHECK(no_leak());
    }
    printf("note random: 8 seeds, %u bytes echoed, %u write blocks, 0 mismatches\n", total,
           blocks);
    finish();
}

int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);
    printf("tls bio host tests: lwIP %s, Mbed TLS %s\n", LWIP_VERSION_STRING,
           MBEDTLS_VERSION_STRING);
    case_args();
    case_echo();
    case_partial();
    case_want();
    case_retry();
    case_lwip_alloc();
    case_tls_alloc();
    case_transport();
    case_close();
    case_hello_request();
    case_handshake_hold();
    case_random();
    drain();
    if (failures != 0) {
        printf("tls bio host tests: %d failed\n", failures);
        return 1;
    }
    printf("tls bio host tests: ok\n");
    return 0;
}
