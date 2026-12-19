// SPDX-License-Identifier: Apache-2.0
//
// `_zhtest`: the host side of the N64 HTTP client test on the unix port.
//
// It supplies the runtime port functions modznet.c and the client binding
// need, a real plain HTTP and verified TLS server on the pinned lwIP core
// with Mbed TLS, and the `znh_service_t` transport over the production N30 to
// N36 files. Certificates are the N36 fixtures generated at test time.
//
// Schedule: Python calls `zhtest.step()` to advance lwIP time, pump the
// loopback netif and let the in-stack servers run. The binding's own calls
// (done/result/readinto) drive the client transport through the service.

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <time.h>

#include "py/obj.h"
#include "py/runtime.h"
#include "py/mperrno.h"
#include "py/mphal.h"

#include "lwip/init.h"
#include "lwip/ip4.h"
#include "lwip/mem.h"
#include "lwip/memp.h"
#include "lwip/netif.h"
#include "lwip/pbuf.h"
#include "lwip/priv/tcp_priv.h"
#include "lwip/tcp.h"
#include "lwip/timeouts.h"

#include "mbedtls/ctr_drbg.h"
#include "mbedtls/entropy.h"
#include "mbedtls/pk.h"
#include "mbedtls/platform_time.h"
#include "mbedtls/ssl.h"
#include "mbedtls/x509_crt.h"

#include "modznet.h"
#include "net_abi.h"
#include "tcp_close.h"
#include "tcp_connect.h"
#include "tcp_rx.h"
#include "tcp_tx.h"
#include "tls_bio.h"
#include "tls_client.h"
#include "trust.h"
#include "zeniba_ipc_py.h"
#include "zeniba_net_ops.h"
#include "zeniba_ops.h"
#include "znet_http_client.h"

// ---- runtime ports ---------------------------------------------------------

static bool bound;
static uint8_t bound_slot;
static uint32_t bound_generation;

MP_REGISTER_ROOT_POINTER(mp_obj_t zhtest_roots[ZO_SLOTS * ZO_PER_SLOT]);

uint32_t zo_port_lock(void) {
    return 0;
}
void zo_port_unlock(uint32_t state) {
    (void)state;
}
uint32_t zno_port_lock(void) {
    return 0;
}
void zno_port_unlock(uint32_t state) {
    (void)state;
}

void zi_port_bound(uint8_t *slot, uint32_t *generation) {
    if (!bound) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("no instance on this thread"));
    }
    *slot = bound_slot;
    *generation = bound_generation;
}

mp_obj_t *zi_port_roots(uint8_t slot) {
    return &MP_STATE_VM(zhtest_roots)[slot * ZO_PER_SLOT];
}

// ---- clock, random and Mbed TLS platform hooks -----------------------------

#define CLOCK_SET   1767225600 /* 2026-01-01 */
#define CLOCK_UNSET 1609459200 /* 2021-01-01 */
static int64_t fixed_utc = CLOCK_SET;
static uint32_t ticks_ms = 0xfffff000u;
static uint32_t rand_state = 1;

unsigned int harness_rand(void) {
    rand_state = rand_state * 1103515245u + 12345u;
    return rand_state >> 8;
}

uint32_t zhtest_ticks_ms(void) {
    return ticks_ms;
}
uint64_t zhtest_time_ns(void) {
    return (uint64_t)fixed_utc * 1000000000ULL + (uint64_t)ticks_ms * 1000000ULL;
}
u32_t sys_now(void) {
    return ticks_ms;
}
time_t rp2_rtctime_seconds(time_t *timer) {
    time_t now = (time_t)(fixed_utc + ticks_ms / 1000u);
    if (timer != NULL) {
        *timer = now;
    }
    return now;
}
mbedtls_ms_time_t mbedtls_ms_time(void) {
    return (mbedtls_ms_time_t)fixed_utc * 1000 + (mbedtls_ms_time_t)ticks_ms;
}
void *m_tracked_calloc(size_t nmemb, size_t size) {
    return calloc(nmemb, size);
}
void m_tracked_free(void *ptr) {
    free(ptr);
}
int mbedtls_hardware_poll(void *data, unsigned char *output, size_t len, size_t *olen) {
    (void)data;
    for (size_t i = 0; i < len; ++i) {
        rand_state = rand_state * 1664525u + 1013904223u;
        output[i] = (unsigned char)(rand_state >> 24);
    }
    if (olen != NULL) {
        *olen = len;
    }
    return 0;
}

// ---- trust stand-ins for the extracted N34 functions -----------------------

uint32_t zpv_generation(void) {
    return 5;
}
int zpv_attached(void) {
    return 1;
}

// ---- fixtures --------------------------------------------------------------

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
        rp2_rtctime_seconds(NULL);
        exit(1);
    }
    b->n = fread(b->d, 1, sizeof b->d, f);
    fclose(f);
}
static struct blob fx_ca, fx_other_ca;
static struct blob fx_crt[4], fx_key[4];
enum { LEAF_GOOD, LEAF_EXPIRED, LEAF_FUTURE, LEAF_WRONGCA };
static const char *leaf_names[4] = {"good", "expired", "future", "wrongca"};

static zt_anchor_t anchor;
static void set_anchor_blob(const uint8_t *d, size_t n) {
    memset(&anchor, 0, sizeof anchor);
    if (n > ZT_MAX) {
        return;
    }
    memcpy(anchor.der, d, n);
    anchor.len = (uint16_t)n;
    anchor.form = (uint8_t)zt_form_of(d, n);
    if (anchor.form == ZT_FORM_DER && zt_der_shape(d, n) != ZT_OK) {
        anchor.form = ZT_FORM_NONE;
    }
    if (anchor.form == ZT_FORM_PEM) {
        anchor.der[n] = 0;
    }
    anchor.generation = anchor.form == ZT_FORM_NONE ? 0 : 5;
}

// ---- lwIP loopback netif ---------------------------------------------------

#define WIRE_SLOTS 128
#define FRAME_MAX 1600
struct frame {
    uint16_t len;
    uint8_t data[FRAME_MAX];
};
static struct netif nif;
static struct frame wire[WIRE_SLOTS];
static unsigned wire_head, wire_count;

static err_t fake_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)n;
    (void)dst;
    if (wire_count == WIRE_SLOTS || p->tot_len > FRAME_MAX) {
        return ERR_OK;
    }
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
static void pump(void) {
    unsigned guard = 0;
    while (wire_count > 0 && guard++ < 10000) {
        struct frame *f = &wire[wire_head];
        wire_head = (wire_head + 1) % WIRE_SLOTS;
        wire_count--;
        struct pbuf *p = pbuf_alloc(PBUF_RAW, f->len, PBUF_POOL);
        if (p != NULL) {
            pbuf_take(p, f->data, f->len);
            if (nif.input(p, &nif) != ERR_OK) {
                pbuf_free(p);
            }
        }
    }
}

// ---- Mbed TLS server fixture ----------------------------------------------

#define HOST_ADDR PP_HTONL(LWIP_MAKEU32(10, 0, 0, 1))
#define PORT_PLAIN 8080
#define PORT_TLS 8443
#define SRV_IN 8192
#define SRV_REQ 24000
#define SRV_INFLIGHT (2 * TCP_MSS)
#define SRV_CONNS 4

static mbedtls_entropy_context entropy;
static mbedtls_ctr_drbg_context drbg;
static mbedtls_ssl_config sconf;
static mbedtls_x509_crt scrt;
static mbedtls_pk_context skey;
static bool sconf_live;
static char sni_seen[64];
static int sni_calls;

static int srv_sni(void *p, mbedtls_ssl_context *ssl, const unsigned char *name, size_t len) {
    (void)p;
    (void)ssl;
    sni_calls++;
    if (len >= sizeof sni_seen) {
        len = sizeof sni_seen - 1;
    }
    memcpy(sni_seen, name, len);
    sni_seen[len] = 0;
    return 0;
}

typedef struct {
    bool used;
    struct tcp_pcb *pcb;
    bool tls;
    mbedtls_ssl_context ssl;
    bool ssl_init;
    bool ready;
    bool broken;
    bool fin;
    bool head_seen;
    bool responded;
    bool close_notified;
    uint8_t in[SRV_IN];
    size_t in_len;
    uint8_t req[SRV_REQ];
    size_t req_len;
    size_t resp_off;
    size_t resp_pending;
    uint32_t raw_in;
} sconn_t;

static sconn_t conns[SRV_CONNS];
static struct tcp_pcb *plain_listener, *tls_listener;
static uint32_t accepted_count, requests_count;

static void srv_config(int leaf) {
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
    if (mbedtls_x509_crt_parse_der(&scrt, fx_crt[leaf].d, fx_crt[leaf].n) != 0 ||
        mbedtls_pk_parse_key(&skey, fx_key[leaf].d, fx_key[leaf].n, NULL, 0,
                             mbedtls_ctr_drbg_random, &drbg) != 0 ||
        mbedtls_ssl_conf_own_cert(&sconf, &scrt, &skey) != 0) {
        printf("FAIL server fixture %s\n", leaf_names[leaf]);
        exit(1);
    }
}

static sconn_t *find_conn(void *arg) {
    sconn_t *s = (sconn_t *)arg;
    return s;
}

static void srv_pcb_closed(sconn_t *s) {
    s->pcb = NULL;
}

static void srv_err(void *arg, err_t err) {
    (void)err;
    sconn_t *s = find_conn(arg);
    if (s != NULL) {
        srv_pcb_closed(s);
    }
}

static void srv_append_request(sconn_t *s, const uint8_t *data, size_t len);

static err_t srv_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)err;
    sconn_t *s = find_conn(arg);
    if (p == NULL) {
        s->fin = true;
        return ERR_OK;
    }
    if (s->tls) {
        if (s->in_len + p->tot_len > SRV_IN) {
            return ERR_MEM;
        }
        pbuf_copy_partial(p, s->in + s->in_len, p->tot_len, 0);
        s->in_len += p->tot_len;
        s->raw_in += p->tot_len;
        pbuf_free(p);
        return ERR_OK;
    }
    uint8_t tmp[FRAME_MAX];
    if (p->tot_len <= sizeof(tmp)) {
        pbuf_copy_partial(p, tmp, p->tot_len, 0);
        srv_append_request(s, tmp, p->tot_len);
        s->raw_in += p->tot_len;
    }
    tcp_recved(pcb, p->tot_len);
    pbuf_free(p);
    return ERR_OK;
}

static int srv_bio_send(void *ctx, const unsigned char *buf, size_t len) {
    sconn_t *s = ctx;
    if (s->pcb == NULL) {
        return MBEDTLS_ERR_SSL_INTERNAL_ERROR;
    }
    size_t queued = TCP_SND_BUF - tcp_sndbuf(s->pcb);
    size_t n = queued >= SRV_INFLIGHT ? 0 : SRV_INFLIGHT - queued;
    if (n > tcp_sndbuf(s->pcb)) {
        n = tcp_sndbuf(s->pcb);
    }
    if (n > len) {
        n = len;
    }
    if (n == 0 || tcp_write(s->pcb, buf, (u16_t)n, TCP_WRITE_FLAG_COPY) != ERR_OK) {
        return MBEDTLS_ERR_SSL_WANT_WRITE;
    }
    tcp_output(s->pcb);
    return (int)n;
}

static int srv_bio_recv(void *ctx, unsigned char *buf, size_t len) {
    sconn_t *s = ctx;
    size_t n = s->in_len < len ? s->in_len : len;
    if (n == 0) {
        return s->fin ? 0 : MBEDTLS_ERR_SSL_WANT_READ;
    }
    memcpy(buf, s->in, n);
    memmove(s->in, s->in + n, s->in_len - n);
    s->in_len -= n;
    if (s->pcb != NULL) {
        tcp_recved(s->pcb, (u16_t)n);
    }
    return (int)n;
}

static void srv_append_request(sconn_t *s, const uint8_t *data, size_t len) {
    if (s->req_len + len > SRV_REQ) {
        len = SRV_REQ - s->req_len;
    }
    memcpy(s->req + s->req_len, data, len);
    s->req_len += len;
}

static void srv_accept_common(struct tcp_pcb *pcb, bool tls) {
    for (unsigned i = 0; i < SRV_CONNS; ++i) {
        sconn_t *s = &conns[i];
        if (s->used) {
            continue;
        }
        memset(s, 0, sizeof(*s));
        s->used = true;
        s->pcb = pcb;
        s->tls = tls;
        tcp_arg(pcb, s);
        tcp_err(pcb, srv_err);
        tcp_recv(pcb, srv_recv);
        tcp_nagle_disable(pcb);
        if (tls) {
            mbedtls_ssl_init(&s->ssl);
            s->ssl_init = true;
            if (mbedtls_ssl_setup(&s->ssl, &sconf) != 0) {
                s->broken = true;
            }
            mbedtls_ssl_set_bio(&s->ssl, s, srv_bio_send, srv_bio_recv, NULL);
        }
        accepted_count++;
        return;
    }
    tcp_abort(pcb);
}

static err_t srv_accept_tls(void *arg, struct tcp_pcb *pcb, err_t err) {
    (void)arg;
    (void)err;
    srv_accept_common(pcb, true);
    return ERR_OK;
}
static err_t srv_accept_plain(void *arg, struct tcp_pcb *pcb, err_t err) {
    (void)arg;
    (void)err;
    srv_accept_common(pcb, false);
    return ERR_OK;
}

static bool cfg_chunked, cfg_close, cfg_omit_body, cfg_stall;
static size_t cfg_pace = 700;
static uint8_t cfg_body[65536];
static size_t cfg_body_len;
static uint8_t cfg_resp[65536 + 4096];
static size_t cfg_resp_len;

static void configure_response(int status, const uint8_t *headers, size_t headers_len,
                               const uint8_t *body, size_t body_len, bool chunked,
                               bool close_delimited, bool omit_body, bool stall, size_t pace) {
    cfg_body_len = body_len > sizeof(cfg_body) ? sizeof(cfg_body) : body_len;
    memcpy(cfg_body, body, cfg_body_len);
    cfg_chunked = chunked;
    cfg_close = close_delimited;
    cfg_omit_body = omit_body;
    cfg_stall = stall;
    cfg_pace = pace;
    size_t o = 0;
    o += (size_t)snprintf((char *)cfg_resp + o, 128, "HTTP/1.1 %d Status\r\n", status);
    if (headers_len > 0 && o + headers_len < sizeof(cfg_resp)) {
        memcpy(cfg_resp + o, headers, headers_len);
        o += headers_len;
    }
    if (!close_delimited) {
        if (chunked) {
            o += (size_t)snprintf((char *)cfg_resp + o, 64, "Transfer-Encoding: chunked\r\n\r\n");
        } else {
            o += (size_t)snprintf((char *)cfg_resp + o, 64, "Content-Length: %zu\r\n\r\n",
                                  cfg_body_len);
        }
    } else {
        o += (size_t)snprintf((char *)cfg_resp + o, 4, "\r\n");
    }
    if (!omit_body && !stall) {
        if (chunked) {
            size_t i = 0;
            size_t size = 1;
            while (i < cfg_body_len && o + 32 < sizeof(cfg_resp)) {
                size_t c = cfg_body_len - i < size ? cfg_body_len - i : size;
                o += (size_t)snprintf((char *)cfg_resp + o, 16, "%zx\r\n", c);
                memcpy(cfg_resp + o, cfg_body + i, c);
                o += c;
                memcpy(cfg_resp + o, "\r\n", 2);
                o += 2;
                i += c;
                size = size * 3 + 7;
            }
            if (o + 5 < sizeof(cfg_resp)) {
                memcpy(cfg_resp + o, "0\r\n\r\n", 5);
                o += 5;
            }
        } else {
            if (o + cfg_body_len <= sizeof(cfg_resp)) {
                memcpy(cfg_resp + o, cfg_body, cfg_body_len);
                o += cfg_body_len;
            }
        }
    }
    cfg_resp_len = o;
}

static size_t find_head_end(const uint8_t *req, size_t len) {
    for (size_t i = 0; i + 4 <= len; ++i) {
        if (memcmp(req + i, "\r\n\r\n", 4) == 0) {
            return i + 4;
        }
    }
    return 0;
}

static size_t request_content_length(const uint8_t *req, size_t head_len) {
    for (size_t i = 2; i + 16 <= head_len; ++i) {
        if (strncasecmp((const char *)req + i, "content-length:", 15) == 0 &&
            (i == 2 || req[i - 2] == '\r' || req[i - 2] == '\n' || req[i - 1] == '\n' ||
             req[i - 1] == '\r')) {
            size_t j = i + 15;
            while (j < head_len && (req[j] == ' ' || req[j] == '\t')) {
                ++j;
            }
            size_t n = 0;
            while (j < head_len && req[j] >= '0' && req[j] <= '9') {
                n = n * 10 + (size_t)(req[j] - '0');
                ++j;
            }
            return n;
        }
    }
    return 0;
}

static bool request_complete(const sconn_t *s, size_t *head_len_out) {
    size_t hl = find_head_end(s->req, s->req_len);
    if (hl == 0) {
        return false;
    }
    if (head_len_out != NULL) {
        *head_len_out = hl;
    }
    size_t cl = request_content_length(s->req, hl);
    return s->req_len >= hl + cl;
}

static void srv_close_pcb(sconn_t *s) {
    if (s->pcb != NULL) {
        struct tcp_pcb *p = s->pcb;
        s->pcb = NULL;
        tcp_arg(p, NULL);
        tcp_err(p, NULL);
        tcp_recv(p, NULL);
        if (tcp_close(p) != ERR_OK) {
            tcp_abort(p);
        }
    }
}

static void srv_step_conn(sconn_t *s) {
    if (!s->used || s->broken) {
        return;
    }
    if (s->tls) {
        if (!s->ready) {
            int r = mbedtls_ssl_handshake(&s->ssl);
            if (r == 0) {
                s->ready = true;
            } else if (r != MBEDTLS_ERR_SSL_WANT_READ && r != MBEDTLS_ERR_SSL_WANT_WRITE) {
                s->broken = true;
                return;
            }
        }
        if (s->ready && !s->fin) {
            for (;;) {
                unsigned char buf[1024];
                int r = mbedtls_ssl_read(&s->ssl, buf, sizeof buf);
                if (r > 0) {
                    srv_append_request(s, buf, (size_t)r);
                    continue;
                }
                if (r == MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY) {
                    s->fin = true;
                } else if (r == MBEDTLS_ERR_SSL_WANT_READ ||
                           r == MBEDTLS_ERR_SSL_WANT_WRITE) {
                    // wait
                } else if (r == 0) {
                    s->fin = true;
                } else {
                    s->broken = true;
                }
                break;
            }
        }
    }
    if (!s->head_seen) {
        size_t hl = find_head_end(s->req, s->req_len);
        if (hl != 0) {
            s->head_seen = true;
            requests_count++;
        }
    }
    if (!s->responded && request_complete(s, NULL)) {
        s->responded = true;
        s->resp_off = 0;
    }
    if (s->responded && !cfg_stall && s->resp_off < cfg_resp_len) {
        size_t n = cfg_pace == 0 ? cfg_resp_len - s->resp_off : cfg_pace;
        if (n > cfg_resp_len - s->resp_off) {
            n = cfg_resp_len - s->resp_off;
        }
        if (s->tls) {
            if (s->resp_pending != 0) {
                n = s->resp_pending;
            }
            int w = mbedtls_ssl_write(&s->ssl, cfg_resp + s->resp_off, n);
            if (w > 0) {
                s->resp_off += (size_t)w;
                s->resp_pending = 0;
            } else if (w == MBEDTLS_ERR_SSL_WANT_WRITE || w == MBEDTLS_ERR_SSL_WANT_READ) {
                s->resp_pending = n;
            } else {
                s->broken = true;
                return;
            }
        } else if (s->pcb != NULL) {
            size_t room = tcp_sndbuf(s->pcb);
            if (n > room) {
                n = room;
            }
            if (n > 0) {
                if (tcp_write(s->pcb, cfg_resp + s->resp_off, (u16_t)n, TCP_WRITE_FLAG_COPY) ==
                    ERR_OK) {
                    tcp_output(s->pcb);
                    s->resp_off += n;
                }
            }
        }
    }
    if (s->responded && !cfg_stall && s->resp_off >= cfg_resp_len && !s->close_notified) {
        if (s->tls) {
            int r = mbedtls_ssl_close_notify(&s->ssl);
            if (r == MBEDTLS_ERR_SSL_WANT_WRITE || r == MBEDTLS_ERR_SSL_WANT_READ) {
                return;
            }
            s->close_notified = true;
        } else {
            s->close_notified = true;
        }
        srv_close_pcb(s);
    }
}

// ---- client transport service (znh_service_t) ------------------------------

#define CSLOTS ZNH_RESPONSE_SLOTS
typedef struct cslot_s {
    bool used;
    zn_identity_t id;
    bool tls;
    zn_tls_client_t tls_client;
    uint8_t scheme;
    char host[256];
    uint16_t port;
    bool dns;
    uint32_t dns_polls;
    bool started_connect;
    bool connecting;
    bool adopted;
    bool tls_started;
    bool tls_ready;
    bool failed;
    int32_t fail_code;
} cslot_t;
static cslot_t cs[CSLOTS];

static zn_tcp_connect_t table;
static zn_tcp_rx_t rx;
static zn_tcp_close_t cl;
static zn_tcp_tx_t tx;
static uint32_t sequence = 1;
static uint32_t write_cap; // 0 = no artificial cap

static void ignore_signal(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    (void)index;
    (void)generation;
    (void)flags;
}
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
static void tls_lock(void *ctx) {
    (void)ctx;
}
static void tls_unlock(void *ctx) {
    (void)ctx;
}
static const zn_tls_bio_lock_t port_lock = {tls_lock, tls_unlock, NULL};

static int32_t map_tls_code(uint8_t code) {
    switch (code) {
        case ZN_TLS_ERR_CLOCK: return ZNH_E_CLOCK;
        case ZN_TLS_ERR_CERT_CHAIN: return ZNH_E_CERT_CHAIN;
        case ZN_TLS_ERR_CERT_NAME: return ZNH_E_CERT_NAME;
        case ZN_TLS_ERR_CERT_TIME: return ZNH_E_CERT_TIME;
        default: return ZNH_E_TLS;
    }
}

static int32_t map_status(zn_status_t st) {
    switch (st) {
        case ZN_STATUS_WOULD_BLOCK: return ZNH_E_AGAIN;
        case ZN_STATUS_INVALID: return ZNH_E_INVAL;
        case ZN_STATUS_STALE: return ZNH_E_BADF;
        case ZN_STATUS_BUSY: return ZNH_E_AGAIN;
        case ZN_STATUS_NO_SPACE: return ZNH_E_NOMEM;
        case ZN_STATUS_CLOSED: return ZNH_E_CONNRESET;
        case ZN_STATUS_CANCELLED: return ZNH_E_CONNABORTED;
        default: return ZNH_E_IO;
    }
}

static int find_cslot(const zn_identity_t *id) {
    for (size_t i = 0; i < CSLOTS; ++i) {
        if (cs[i].used && memcmp(&cs[i].id, id, sizeof(*id)) == 0) {
            return i;
        }
    }
    return -1;
}

static void cslot_free(cslot_t *s) {
    if (s->tls_started) {
        zn_tls_client_free(&s->tls_client);
        s->tls_started = false;
    }
    if (s->adopted) {
        zn_tcp_close_stream(&cl, &rx, &s->id, ticks_ms, 1000);
        s->adopted = false;
    }
    if (s->connecting) {
        zn_tcp_connect_release(&table, &s->id);
        s->connecting = false;
    }
    s->used = false;
}

// The service table ---------------------------------------------------------

static int32_t svc_open(void *ctx, uint8_t slot, uint32_t generation, uint8_t scheme,
                        const uint8_t *host, uint32_t host_len, uint16_t port,
                        uint32_t check_clock, uint32_t now, zn_identity_t *out) {
    (void)ctx;
    (void)now;
    if (host_len == 0 || host_len >= 256 || port == 0) {
        return -ZNH_E_INVAL;
    }
    int idx = -1;
    for (size_t i = 0; i < CSLOTS; ++i) {
        if (!cs[i].used) {
            idx = i;
            break;
        }
    }
    if (idx < 0) {
        return -ZNH_E_NOMEM;
    }
    memset(&cs[idx], 0, sizeof(cs[idx]));
    cs[idx].used = true;
    cs[idx].scheme = scheme;
    cs[idx].tls = scheme == ZNH_SCHEME_HTTPS;
    memcpy(cs[idx].host, host, host_len);
    cs[idx].host[host_len] = 0;
    cs[idx].port = port;
    cs[idx].id = (zn_identity_t){
        .vm_epoch = 1,
        .generation = generation,
        .interface_epoch = 7,
        .sequence = sequence++,
        .index = (uint16_t)(idx + 1),
        .slot = slot,
        .reserved = 0,
    };
    cs[idx].dns = true;
    if (cs[idx].tls && check_clock && fixed_utc < CLOCK_SET) {
        cs[idx].failed = true;
        cs[idx].fail_code = ZNH_E_CLOCK;
        cs[idx].dns = false;
    }
    *out = cs[idx].id;
    return 0;
}

static int32_t svc_state(void *ctx, const zn_identity_t *id, znh_state_t *out) {
    (void)ctx;
    int idx = find_cslot(id);
    if (idx < 0) {
        return -ZNH_E_BADF;
    }
    cslot_t *s = &cs[idx];
    memset(out, 0, sizeof(*out));
    if (s->failed) {
        out->kind = 2;
        out->code = -s->fail_code;
        return 0;
    }
    if (s->dns) {
        if (++s->dns_polls < 2) {
            out->kind = 0;
            return 0;
        }
        s->dns = false;
    }
    if (!s->started_connect && !s->connecting && !s->adopted) {
        zn_status_t st = zn_tcp_connect_start(&table, &s->id, s->id.interface_epoch, HOST_ADDR,
                                              s->port, ticks_ms, 900000);
        if (st != ZN_STATUS_OK) {
            s->failed = true;
            s->fail_code = map_status(st);
            out->kind = 2;
            out->code = -s->fail_code;
            return 0;
        }
        s->started_connect = true;
        s->connecting = true;
        out->kind = 0;
        return 0;
    }
    if (s->connecting) {
        zn_tcp_connect_result_t r;
        zn_status_t st = zn_tcp_connect_result(&table, &s->id, &r);
        if (st != ZN_STATUS_OK) {
            s->failed = true;
            s->fail_code = map_status(st);
            out->kind = 2;
            out->code = -s->fail_code;
            return 0;
        }
        if (r.state == ZN_TCP_CONNECT_CONNECTING || r.state == ZN_TCP_CONNECT_FREE) {
            out->kind = 0;
            return 0;
        }
        if (r.state != ZN_TCP_CONNECT_CONNECTED) {
            s->failed = true;
            s->fail_code = (r.reason == ZN_TCP_REASON_TIMEOUT) ? ZNH_E_TIMEDOUT
                                                               : ZNH_E_CONNREFUSED;
            out->kind = 2;
            out->code = -s->fail_code;
            return 0;
        }
        st = zn_tcp_rx_adopt(&rx, &table, &s->id);
        if (st != ZN_STATUS_OK) {
            s->failed = true;
            s->fail_code = map_status(st);
            out->kind = 2;
            out->code = -s->fail_code;
            return 0;
        }
        s->connecting = false;
        s->adopted = true;
    }
    if (s->tls && !s->tls_ready) {
        if (!s->tls_started) {
            zn_tls_client_params_t p = {
                .anchor = &anchor,
                .host = s->host,
                .check_clock = 1,
                .utc_year = fixed_utc >= CLOCK_SET ? 2026 : 2021,
                .f_rng = mbedtls_ctr_drbg_random,
                .p_rng = &drbg,
                .rx = &rx,
                .tx = &tx,
                .id = &s->id,
                .lock = &port_lock,
            };
            zn_status_t st = zn_tls_client_start(&s->tls_client, &p);
            if (st != ZN_STATUS_OK) {
                s->failed = true;
                s->fail_code = s->tls_client.code != ZN_TLS_OK ? map_tls_code(s->tls_client.code)
                                                        : map_status(st);
                s->tls_started = true;
                out->kind = 2;
                out->code = -s->fail_code;
                return 0;
            }
            s->tls_started = true;
        }
        zn_status_t st = zn_tls_client_handshake(&s->tls_client);
        if (st == ZN_STATUS_OK) {
            s->tls_ready = true;
        } else if (st == ZN_STATUS_WOULD_BLOCK || st == ZN_STATUS_BUSY) {
            out->kind = 0;
            return 0;
        } else {
            s->failed = true;
            s->fail_code = s->tls_client.code != ZN_TLS_OK ? map_tls_code(s->tls_client.code)
                                                    : map_status(st);
            out->kind = 2;
            out->code = -s->fail_code;
            return 0;
        }
    }
    out->kind = 1;
    out->code = 0;
    return 0;
}

static int32_t svc_write(void *ctx, const zn_identity_t *id, const void *buf, uint32_t len,
                         uint32_t *written) {
    (void)ctx;
    *written = 0;
    int idx = find_cslot(id);
    if (idx < 0) {
        return -ZNH_E_BADF;
    }
    cslot_t *s = &cs[idx];
    if (s->failed) {
        return -s->fail_code;
    }
    if (write_cap != 0 && len > write_cap) {
        len = write_cap;
    }
    if (s->tls) {
        size_t w = 0;
        zn_status_t st = zn_tls_client_write(&s->tls_client, buf, len, &w);
        if (st == ZN_STATUS_OK) {
            *written = (uint32_t)w;
            return 0;
        }
        if (st == ZN_STATUS_WOULD_BLOCK || st == ZN_STATUS_BUSY) {
            return -ZNH_E_AGAIN;
        }
        s->failed = true;
        s->fail_code = s->tls_client.code != ZN_TLS_OK ? map_tls_code(s->tls_client.code) : map_status(st);
        return -s->fail_code;
    }
    struct tcp_pcb *pcb = zn_tcp_rx_pcb(&rx, id);
    if (pcb == NULL) {
        return -ZNH_E_CONNRESET;
    }
    zn_status_t st = zn_tcp_tx_write(&tx, pcb, buf, len, written);
    if (st == ZN_STATUS_OK) {
        return 0;
    }
    if (st == ZN_STATUS_WOULD_BLOCK) {
        return -ZNH_E_AGAIN;
    }
    s->failed = true;
    s->fail_code = map_status(st);
    return -s->fail_code;
}

static int32_t svc_read(void *ctx, const zn_identity_t *id, void *buf, uint32_t cap,
                        uint32_t *n, uint8_t *clean) {
    (void)ctx;
    *n = 0;
    *clean = 0;
    int idx = find_cslot(id);
    if (idx < 0) {
        return -ZNH_E_BADF;
    }
    cslot_t *s = &cs[idx];
    if (s->failed) {
        return -s->fail_code;
    }
    if (s->tls) {
        size_t got = 0;
        zn_status_t st = zn_tls_client_read(&s->tls_client, buf, cap, &got);
        if (st == ZN_STATUS_OK) {
            *n = (uint32_t)got;
            if (got == 0) {
                *clean = zn_tls_client_eof(&s->tls_client) == ZN_TLS_BIO_EOF_NOTIFY ? 1 : 0;
            }
            return 0;
        }
        if (st == ZN_STATUS_WOULD_BLOCK || st == ZN_STATUS_BUSY) {
            return -ZNH_E_AGAIN;
        }
        s->failed = true;
        s->fail_code = s->tls_client.code != ZN_TLS_OK ? map_tls_code(s->tls_client.code) : map_status(st);
        return -s->fail_code;
    }
    size_t got = 0;
    zn_status_t st = zn_tcp_rx_read(&rx, id, buf, cap, &got);
    if (st == ZN_STATUS_OK) {
        *n = (uint32_t)got;
        if (got == 0) {
            *clean = 1;
        }
        return 0;
    }
    if (st == ZN_STATUS_WOULD_BLOCK) {
        return -ZNH_E_AGAIN;
    }
    s->failed = true;
    s->fail_code = map_status(st);
    return -s->fail_code;
}

static int32_t svc_close(void *ctx, const zn_identity_t *id) {
    (void)ctx;
    int idx = find_cslot(id);
    if (idx < 0) {
        return 0;
    }
    cslot_free(&cs[idx]);
    return 0;
}

static void svc_owner_stopped(void *ctx, uint8_t slot, uint32_t generation) {
    (void)ctx;
    for (size_t i = 0; i < CSLOTS; ++i) {
        if (cs[i].used && cs[i].id.slot == slot && cs[i].id.generation == generation) {
            cslot_free(&cs[i]);
        }
    }
}

static void svc_shutdown(void *ctx) {
    (void)ctx;
    for (size_t i = 0; i < CSLOTS; ++i) {
        if (cs[i].used) {
            cslot_free(&cs[i]);
        }
    }
}

static const znh_service_t znh_svc = {
    .open = svc_open,
    .state = svc_state,
    .write = svc_write,
    .read = svc_read,
    .close = svc_close,
    .owner_stopped = svc_owner_stopped,
    .shutdown = svc_shutdown,
};

// ---- setup and drain -------------------------------------------------------

static bool initialized;

static void server_abort_all(void) {
    for (unsigned i = 0; i < SRV_CONNS; ++i) {
        sconn_t *s = &conns[i];
        if (s->pcb != NULL) {
            struct tcp_pcb *p = s->pcb;
            s->pcb = NULL;
            tcp_arg(p, NULL);
            tcp_err(p, NULL);
            tcp_recv(p, NULL);
            tcp_abort(p);
        }
        if (s->ssl_init) {
            mbedtls_ssl_free(&s->ssl);
            s->ssl_init = false;
        }
        s->used = false;
    }
}

static void drain_all(void) {
    for (size_t i = 0; i < CSLOTS; ++i) {
        if (cs[i].used) {
            cslot_free(&cs[i]);
        }
    }
    zn_tcp_close_reset(&cl, 0xffffffffu);
    for (unsigned i = 0; i < ZN_TCP_RX_INDICES; ++i) {
        if (rx.entries[i].info.state != ZN_TCP_RX_FREE) {
            zn_tcp_rx_release(&rx, &rx.entries[i].identity);
        }
    }
    for (unsigned i = 0; i < ZN_TCP_CONNECT_INDICES; ++i) {
        if (table.entries[i].result.state != ZN_TCP_CONNECT_FREE) {
            zn_tcp_connect_release(&table, &table.entries[i].identity);
        }
    }
    server_abort_all();
    for (uint32_t i = 0; i < 2 * TCP_MSL + 5000; ++i) {
        ticks_ms++;
        sys_check_timeouts();
        pump();
    }
    wire_head = wire_count = 0;
}

static void ensure_init(const char *dir) {
    if (initialized && dir != NULL) {
        return; // fixtures already loaded; init() idempotent
    }
    if (!initialized) {
        fixdir = dir;
        load("ca.der", &fx_ca);
        load("other-ca.der", &fx_other_ca);
        for (int i = 0; i < 4; ++i) {
            char n[32];
            snprintf(n, sizeof n, "%s.der", leaf_names[i]);
            load(n, &fx_crt[i]);
            snprintf(n, sizeof n, "%s.key", leaf_names[i]);
            load(n, &fx_key[i]);
        }
        set_anchor_blob(fx_ca.d, fx_ca.n);
        lwip_init();
        ip4_addr_t a, m, g;
        IP4_ADDR(&a, 10, 0, 0, 1);
        IP4_ADDR(&m, 255, 255, 255, 0);
        IP4_ADDR(&g, 0, 0, 0, 0);
        netif_add(&nif, &a, &m, &g, NULL, fake_init, ip4_input);
        netif_set_default(&nif);
        netif_set_up(&nif);
        netif_set_link_up(&nif);
        struct tcp_pcb *lp = tcp_new_ip_type(IPADDR_TYPE_V4);
        tcp_bind(lp, IP4_ADDR_ANY, PORT_PLAIN);
        plain_listener = tcp_listen_with_backlog(lp, 4);
        struct tcp_pcb *lt = tcp_new_ip_type(IPADDR_TYPE_V4);
        tcp_bind(lt, IP4_ADDR_ANY, PORT_TLS);
        tls_listener = tcp_listen_with_backlog(lt, 4);
        tcp_accept(plain_listener, srv_accept_plain);
        tcp_accept(tls_listener, srv_accept_tls);
        mbedtls_entropy_init(&entropy);
        mbedtls_ctr_drbg_init(&drbg);
        mbedtls_ctr_drbg_seed(&drbg, mbedtls_entropy_func, &entropy,
                              (const unsigned char *)"zn-http", 7);
        srv_config(LEAF_GOOD);
        zn_tcp_connect_init(&table, ignore_signal, NULL);
        zn_tcp_rx_init(&rx, ignore_signal, NULL, 1024, 12);
        zn_tcp_rx_hooks_t hooks = {tx_sent, tx_poll, NULL};
        zn_tcp_rx_hooks(&rx, &hooks);
        zn_tcp_close_init(&cl);
        zn_tcp_tx_init(&tx);
        znh_bind(&znh_svc, NULL);
        bound = true;
        bound_slot = 0;
        bound_generation = 1;
        initialized = true;
    }
}

// ---- Python module ---------------------------------------------------------

static mp_obj_t zt_init(mp_obj_t path_in) {
    const char *path = mp_obj_str_get_str(path_in);
    ensure_init(path);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_init_obj, zt_init);

static mp_obj_t zt_reset(void) {
    drain_all();
    accepted_count = 0;
    requests_count = 0;
    write_cap = 0;
    sni_calls = 0;
    sni_seen[0] = 0;
    cfg_chunked = cfg_close = cfg_omit_body = cfg_stall = false;
    cfg_pace = 700;
    cfg_body_len = 0;
    cfg_resp_len = 0;
    fixed_utc = CLOCK_SET;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_reset_obj, zt_reset);

static mp_obj_t zt_configure(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    int status = (int)mp_obj_get_int(args[0]);
    mp_buffer_info_t hb, bb;
    mp_get_buffer_raise(args[1], &hb, MP_BUFFER_READ);
    mp_get_buffer_raise(args[2], &bb, MP_BUFFER_READ);
    bool chunked = mp_obj_is_true(args[3]);
    bool close_delimited = mp_obj_is_true(args[4]);
    bool omit_body = mp_obj_is_true(args[5]);
    bool stall = mp_obj_is_true(args[6]);
    size_t pace = (size_t)mp_obj_get_int(args[7]);
    configure_response(status, hb.buf, hb.len, bb.buf, bb.len, chunked, close_delimited,
                       omit_body, stall, pace);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_configure_obj, 8, 8, zt_configure);

static mp_obj_t zt_server_leaf(mp_obj_t leaf_in) {
    int leaf = (int)mp_obj_get_int(leaf_in);
    if (leaf < 0 || leaf > 3) {
        mp_raise_ValueError(MP_ERROR_TEXT("leaf"));
    }
    srv_config(leaf);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_server_leaf_obj, zt_server_leaf);

static mp_obj_t zt_set_anchor(mp_obj_t which_in) {
    int which = (int)mp_obj_get_int(which_in);
    if (which == 0) {
        set_anchor_blob(fx_ca.d, fx_ca.n);
    } else if (which == 1) {
        set_anchor_blob(fx_other_ca.d, fx_other_ca.n);
    } else if (which == 2) {
        set_anchor_blob(fx_ca.d, 0);
    } else {
        set_anchor_blob(fx_ca.d, fx_ca.n > 10 ? fx_ca.n - 10 : 0);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_set_anchor_obj, zt_set_anchor);

static mp_obj_t zt_set_clock(mp_obj_t on_in) {
    fixed_utc = mp_obj_is_true(on_in) ? CLOCK_SET : CLOCK_UNSET;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_set_clock_obj, zt_set_clock);

static mp_obj_t zt_set_write_cap(mp_obj_t n_in) {
    write_cap = (uint32_t)mp_obj_get_int(n_in);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_set_write_cap_obj, zt_set_write_cap);

static mp_obj_t zt_step(size_t n_args, const mp_obj_t *args) {
    mp_int_t n = n_args > 0 ? mp_obj_get_int(args[0]) : 1;
    if (n < 1) {
        n = 1;
    }
    for (mp_int_t i = 0; i < n; ++i) {
        ticks_ms++;
        sys_check_timeouts();
        pump();
        for (unsigned k = 0; k < SRV_CONNS; ++k) {
            srv_step_conn(&conns[k]);
        }
        pump();
        zn_tcp_connect_poll(&table, ticks_ms);
        zn_tcp_close_poll(&cl, ticks_ms);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_step_obj, 0, 1, zt_step);

static mp_obj_t zt_accepted(void) {
    return mp_obj_new_int_from_uint(accepted_count);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_accepted_obj, zt_accepted);

static mp_obj_t zt_requests(void) {
    return mp_obj_new_int_from_uint(requests_count);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_requests_obj, zt_requests);

static mp_obj_t zt_request_len(size_t n_args, const mp_obj_t *args) {
    int idx = n_args > 0 ? (int)mp_obj_get_int(args[0]) : 0;
    if (idx < 0 || idx >= SRV_CONNS || !conns[idx].used) {
        return MP_OBJ_NEW_SMALL_INT(-1);
    }
    return mp_obj_new_int_from_uint((uint32_t)conns[idx].req_len);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_request_len_obj, 0, 1, zt_request_len);

static mp_obj_t zt_request_bytes(size_t n_args, const mp_obj_t *args) {
    int idx = n_args > 0 ? (int)mp_obj_get_int(args[0]) : 0;
    if (idx < 0 || idx >= SRV_CONNS || !conns[idx].used) {
        return mp_const_none;
    }
    return mp_obj_new_bytes(conns[idx].req, conns[idx].req_len);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_request_bytes_obj, 0, 1, zt_request_bytes);

static mp_obj_t zt_sni(void) {
    return mp_obj_new_str(sni_seen, strlen(sni_seen));
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_sni_obj, zt_sni);

static mp_obj_t zt_bind(mp_obj_t slot_in, mp_obj_t gen_in) {
    bound_slot = (uint8_t)mp_obj_get_int(slot_in);
    bound_generation = (uint32_t)mp_obj_get_int(gen_in);
    bound = true;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_bind_obj, zt_bind);

static mp_obj_t zt_raw(size_t n_args, const mp_obj_t *args) {
    mp_buffer_info_t rb;
    mp_get_buffer_raise(args[0], &rb, MP_BUFFER_READ);
    if (rb.len > sizeof(cfg_resp)) {
        mp_raise_ValueError(MP_ERROR_TEXT("raw response too long"));
    }
    size_t pace = n_args > 1 ? (size_t)mp_obj_get_int(args[1]) : 0;
    cfg_body_len = 0;
    cfg_chunked = false;
    cfg_close = false;
    cfg_omit_body = false;
    cfg_stall = false;
    cfg_pace = pace;
    memcpy(cfg_resp, rb.buf, rb.len);
    cfg_resp_len = rb.len;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_raw_obj, 1, 2, zt_raw);

static mp_obj_t zt_owner_stopped(mp_obj_t slot_in, mp_obj_t gen_in) {
    znh_owner_stopped((uint8_t)mp_obj_get_int(slot_in),
                      (uint32_t)mp_obj_get_int_truncated(gen_in));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_owner_stopped_obj, zt_owner_stopped);

static mp_obj_t zt_http_shutdown(void) {
    znh_shutdown();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_http_shutdown_obj, zt_http_shutdown);

static mp_obj_t zt_http_reset(void) {
    znh_reset();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_http_reset_obj, zt_http_reset);

static const mp_rom_map_elem_t zhtest_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zhtest) },
    { MP_ROM_QSTR(MP_QSTR_init), MP_ROM_PTR(&zt_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&zt_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_configure), MP_ROM_PTR(&zt_configure_obj) },
    { MP_ROM_QSTR(MP_QSTR_server_leaf), MP_ROM_PTR(&zt_server_leaf_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_anchor), MP_ROM_PTR(&zt_set_anchor_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_clock), MP_ROM_PTR(&zt_set_clock_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_write_cap), MP_ROM_PTR(&zt_set_write_cap_obj) },
    { MP_ROM_QSTR(MP_QSTR_step), MP_ROM_PTR(&zt_step_obj) },
    { MP_ROM_QSTR(MP_QSTR_accepted), MP_ROM_PTR(&zt_accepted_obj) },
    { MP_ROM_QSTR(MP_QSTR_requests), MP_ROM_PTR(&zt_requests_obj) },
    { MP_ROM_QSTR(MP_QSTR_request_len), MP_ROM_PTR(&zt_request_len_obj) },
    { MP_ROM_QSTR(MP_QSTR_request_bytes), MP_ROM_PTR(&zt_request_bytes_obj) },
    { MP_ROM_QSTR(MP_QSTR_sni), MP_ROM_PTR(&zt_sni_obj) },
    { MP_ROM_QSTR(MP_QSTR_bind), MP_ROM_PTR(&zt_bind_obj) },
    { MP_ROM_QSTR(MP_QSTR_raw), MP_ROM_PTR(&zt_raw_obj) },
    { MP_ROM_QSTR(MP_QSTR_owner_stopped), MP_ROM_PTR(&zt_owner_stopped_obj) },
    { MP_ROM_QSTR(MP_QSTR_http_shutdown), MP_ROM_PTR(&zt_http_shutdown_obj) },
    { MP_ROM_QSTR(MP_QSTR_http_reset), MP_ROM_PTR(&zt_http_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_LEAF_GOOD), MP_ROM_INT(LEAF_GOOD) },
    { MP_ROM_QSTR(MP_QSTR_LEAF_EXPIRED), MP_ROM_INT(LEAF_EXPIRED) },
    { MP_ROM_QSTR(MP_QSTR_LEAF_FUTURE), MP_ROM_INT(LEAF_FUTURE) },
    { MP_ROM_QSTR(MP_QSTR_LEAF_WRONGCA), MP_ROM_INT(LEAF_WRONGCA) },
};
static MP_DEFINE_CONST_DICT(zhtest_globals, zhtest_globals_table);

const mp_obj_module_t zhtest_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zhtest_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zhtest, zhtest_module);
