#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <string.h>
#include "py/obj.h"
#include "py/runtime.h"
#include "py/mphal.h"
#include "cyw43.h"
#include "pico/multicore.h"
#include "net/net_abi.h"
#include "net/station.h"
#include "net/resolver.h"
#include "net/udp.h"
#include "net/time_query.h"
#include "net/scan.h"
#include "net/scan_service.h"
#include "net/tcp_connect.h"
#include "net/tcp_rx.h"
#include "net/tcp_tx.h"
#include "net/tcp_close.h"
#include "net/tls_bio.h"
#include "net/tls_client.h"
#include "net/trust.h"
#include "net/profile_vfs.h"
#include "runtime/zeniba_net_legacy.h"
#include "runtime/zeniba_net_handover.h"
#include "runtime/zeniba_wifi_native.h"
#include "mbedtls/ctr_drbg.h"
#include "mbedtls/entropy.h"
#include "mbedtls/ssl.h"
#include "mbedtls/x509_crt.h"

/* MP runtime stubs */
const mp_obj_t mp_const_none = 0, mp_const_false = 0, mp_const_true = 1;
const mp_obj_type_t mp_type_RuntimeError = {0}, mp_type_tuple = {0}, mp_type_module = {0};
mp_obj_t mp_import_name(qstr name, mp_obj_t fromlist, mp_obj_t level) { (void)name;(void)fromlist;(void)level; return 0; }
mp_obj_t mp_load_attr(mp_obj_t base, qstr attr) { (void)base;(void)attr; return 0; }
mp_obj_t mp_call_function_0(mp_obj_t f) { (void)f; return 0; }
mp_obj_t mp_call_function_1(mp_obj_t f, mp_obj_t a) { (void)f;(void)a; return 0; }
mp_obj_t mp_call_function_n_kw(mp_obj_t f, size_t n_args, size_t n_kw, const mp_obj_t *args) { (void)f;(void)n_args;(void)n_kw;(void)args; return 0; }
int fake_oserror;
void mp_raise_OSError(int code) { fake_oserror = code; }
void mp_raise_msg(const mp_obj_type_t *t, const char *s) { (void)t;(void)s; }
void mp_raise_TypeError(const char *s) { (void)s; }
void mp_raise_ValueError(const char *s) { (void)s; }
void nlr_raise(mp_obj_t o) { (void)o; }
mp_int_t mp_obj_get_int(mp_obj_t o) { return (mp_int_t)o; }
mp_int_t mp_obj_get_int_truncated(mp_obj_t o) { return (mp_int_t)o; }
mp_obj_t mp_obj_new_int_from_uint(uint32_t v) { return v; }
mp_obj_t mp_obj_new_tuple(size_t n, const mp_obj_t *items) { (void)n;(void)items; return 0; }
mp_obj_t mp_obj_new_bool(int v) { return v ? 1 : 0; }
mp_obj_t mp_obj_new_str(const char *data, size_t len) { (void)data; (void)len; return 0; }
const mp_print_t mp_plat_print = {0};
int mp_printf(const mp_print_t *print, const char *fmt, ...) { (void)print; (void)fmt; return 0; }
mp_obj_t mp_obj_new_list(size_t n, const mp_obj_t *items) { (void)n;(void)items; return 0; }
void mp_obj_list_append(mp_obj_t list, mp_obj_t item) { (void)list;(void)item; }
bool mp_obj_is_callable(mp_obj_t o) { (void)o; return false; }
void mp_obj_dict_store(mp_obj_t d, qstr k, mp_obj_t v) { (void)d;(void)k;(void)v; }
int nlr_push(nlr_buf_t *n) { (void)n; return 0; }
void nlr_pop(void) {}
void nlr_jump(void *v) { (void)v; }
void mp_thread_mutex_init(mp_thread_mutex_t *m) { m->locked = 0; }
void mp_thread_mutex_lock(mp_thread_mutex_t *m, int wait) { (void)m;(void)wait; }
void mp_thread_mutex_unlock(mp_thread_mutex_t *m) { (void)m; }
int get_core_num(void) { return 0; }

/* the runtime the service asks (zeniba_loader.h, zeniba_relay.h) */
int zl_port_current_slot(void) { return -1; }
void zl_port_files_lock(void) {}
void zl_port_files_unlock(void) {}
bool zr_worker_ready(void) { return false; }

/* clock controlled by the test */
uint32_t fake_now_ms = 1000;
uint32_t mp_hal_ticks_ms(void) { return fake_now_ms; }
uint64_t mp_hal_time_ns(void) { return (uint64_t)fake_now_ms * 1000000ull; }

/* radio */
cyw43_t cyw43_state;
int cyw43_tcpip_link_status(cyw43_t *self, int itf) { (void)self;(void)itf; return 0; }
void cyw43_wifi_set_up(cyw43_t *self, int itf, bool up, uint32_t country) { (void)self;(void)itf;(void)up;(void)country; }

/* mbedtls */
void mbedtls_ctr_drbg_init(mbedtls_ctr_drbg_context *ctx) { (void)ctx; }
int mbedtls_ctr_drbg_seed(mbedtls_ctr_drbg_context *ctx, int (*f_entropy)(void *, unsigned char *, size_t), void *p_entropy, const unsigned char *custom, size_t len) { (void)ctx;(void)f_entropy;(void)p_entropy;(void)custom;(void)len; return 0; }
uint32_t fake_drbg_frees;
void mbedtls_ctr_drbg_free(mbedtls_ctr_drbg_context *ctx) { (void)ctx; fake_drbg_frees++; }
int mbedtls_ctr_drbg_random(void *ctx, unsigned char *output, size_t len) { (void)ctx;(void)output;(void)len; return 0; }
void mbedtls_entropy_init(mbedtls_entropy_context *ctx) { (void)ctx; }
void mbedtls_entropy_free(mbedtls_entropy_context *ctx) { (void)ctx; }
int mbedtls_entropy_func(void *ctx, unsigned char *output, size_t len) { (void)ctx;(void)output;(void)len; return 0; }

/* station C leaf stub: the test sets the reading */
zn_station_observation_t fake_obs = {0, false};
void zn_station_init(zn_station_t *st, cyw43_t *cyw) { memset(st, 0, sizeof *st); st->cyw = cyw; }
uint32_t zn_station_joins, zn_station_leaves;
int zn_station_run(zn_station_t *st, int action, const zn_station_config_t *cfg) { (void)st;(void)cfg; if (action == ZN_STATION_ACTION_JOIN || action == ZN_STATION_ACTION_REJOIN) zn_station_joins++; if (action == ZN_STATION_ACTION_LEAVE) zn_station_leaves++; return 0; }
bool zn_station_release_bus(cyw43_t *cyw) { (void)cyw; return false; }
int zn_station_set_power_save(zn_station_t *st, bool on) { (void)st;(void)on; return 0; }
zn_station_observation_t zn_station_observe(zn_station_t *st, zn_link_snapshot_t *snap) { (void)st;(void)snap; return fake_obs; }
int zn_station_scan_link_locked(const zn_station_t *st) { (void)st; return 0; }

/* network leaves */
zn_status_t zn_resolver_init(zn_resolver_t *r, const zn_resolver_port_t *port, uint32_t e) { memset(r, 0, sizeof *r); (void)port; r->epoch = e; return ZN_STATUS_OK; }
void zn_resolver_epoch(zn_resolver_t *r, uint32_t e) { r->epoch = e; }
void zn_resolver_reset(zn_resolver_t *r) { (void)r; }
zn_status_t zn_resolver_start(zn_resolver_t *r, const zn_identity_t *i, uint32_t o, const char *n, size_t l, zn_resolver_answer_t *a) { (void)r;(void)i;(void)o;(void)n;(void)l;(void)a; return ZN_STATUS_INVALID; }
zn_status_t zn_resolver_take(zn_resolver_t *r, const zn_identity_t *i, uint32_t o, zn_resolver_answer_t *a) { (void)r;(void)i;(void)o;(void)a; return ZN_STATUS_STALE; }
zn_status_t zn_resolver_cancel(zn_resolver_t *r, const zn_identity_t *i, uint32_t o) { (void)r;(void)i;(void)o; return ZN_STATUS_STALE; }

zn_status_t zn_udp_init(zn_udp_t *t, void (*s)(void *, uint16_t, uint32_t, uint32_t), void *c) { memset(t, 0, sizeof *t); (void)s;(void)c; return ZN_STATUS_OK; }
uint32_t zn_udp_interface(zn_udp_t *t, uint32_t e) { (void)t;(void)e; return 0; }
uint32_t zn_udp_reset(zn_udp_t *t, uint32_t e) { (void)t;(void)e; return 0; }

zn_status_t zn_time_init(zn_time_t *t, const zn_time_rules_t *r, const zn_time_port_t *p, zn_resolver_t *res, zn_udp_t *u) { memset(t, 0, sizeof *t); (void)r;(void)p;(void)res;(void)u; return ZN_STATUS_OK; }
void zn_time_step(zn_time_t *t, uint8_t link, bool up) { (void)t;(void)link;(void)up; }
uint32_t fake_time_shutdowns;
void zn_time_shutdown(zn_time_t *t) { (void)t; fake_time_shutdowns++; }
int zn_time_query(zn_time_t *t, const zn_identity_t *i, const char *h, size_t l, uint16_t p, uint32_t *id, uint32_t *w) { (void)t;(void)i;(void)h;(void)l;(void)p;(void)id;(void)w; return 1; }
bool zn_time_result(zn_time_t *t, uint32_t id, uint8_t *c, uint32_t *d) { (void)t;(void)id;(void)c;(void)d; return false; }
bool zn_time_utc(zn_time_t *t, uint32_t id, uint32_t *s) { (void)t;(void)id;(void)s; return false; }
bool zn_time_rtt_ms(zn_time_t *t, uint32_t id, int32_t *r) { (void)t;(void)id;(void)r; return false; }
bool zn_time_ignored(zn_time_t *t, uint32_t id, uint32_t *c) { (void)t;(void)id;(void)c; return false; }
void zn_time_cancel(zn_time_t *t, uint32_t id) { (void)t;(void)id; }
uint32_t zn_time_wait_ms(zn_time_t *t) { (void)t; return 0; }

void zn_scansvc_init(const zn_scan_rules_t *r, const zn_scan_station_port_t *p) { (void)r;(void)p; }
void zn_scansvc_open(void) { }
void zn_scansvc_close(void) { }
void zn_scansvc_step(uint32_t now) { (void)now; }
void (*fake_scan_reset_hook)(void);
void zn_scansvc_reset(uint32_t now) { (void)now; if (fake_scan_reset_hook) fake_scan_reset_hook(); }

zn_status_t zn_tcp_connect_init(zn_tcp_connect_t *t, void (*s)(void *, uint16_t, uint32_t, uint32_t), void *c) { memset(t, 0, sizeof *t); (void)s;(void)c; return ZN_STATUS_OK; }
uint32_t zn_tcp_connect_poll(zn_tcp_connect_t *t, uint32_t now) { (void)t;(void)now; return 0; }
uint32_t zn_tcp_connect_reset(zn_tcp_connect_t *t, uint32_t e) { (void)t;(void)e; return 0; }
zn_status_t zn_tcp_connect_start(zn_tcp_connect_t *t, const zn_identity_t *i, uint32_t e, uint32_t a, uint16_t p, uint32_t now, uint32_t timeout) { (void)t;(void)i;(void)e;(void)a;(void)p;(void)now;(void)timeout; return ZN_STATUS_IO; }
zn_status_t zn_tcp_connect_result(const zn_tcp_connect_t *t, const zn_identity_t *i, zn_tcp_connect_result_t *r) { (void)t;(void)i;(void)r; return ZN_STATUS_STALE; }
zn_status_t zn_tcp_connect_release(zn_tcp_connect_t *t, const zn_identity_t *i) { (void)t;(void)i; return ZN_STATUS_STALE; }
uint32_t zn_tcp_connect_interface(zn_tcp_connect_t *t, uint32_t e) { (void)t;(void)e; return 0; }

zn_status_t zn_tcp_rx_init(zn_tcp_rx_t *rx, void (*s)(void *, uint16_t, uint32_t, uint32_t), void *c, uint32_t bytes, uint32_t segs) { memset(rx, 0, sizeof *rx); (void)s;(void)c;(void)bytes;(void)segs; return ZN_STATUS_OK; }
void zn_tcp_rx_hooks(zn_tcp_rx_t *rx, const zn_tcp_rx_hooks_t *h) { (void)rx;(void)h; }
uint32_t zn_tcp_rx_reset(zn_tcp_rx_t *rx, uint32_t e) { (void)rx;(void)e; return 0; }
uint32_t zn_tcp_rx_interface(zn_tcp_rx_t *rx, uint32_t e) { (void)rx;(void)e; return 0; }
zn_status_t zn_tcp_rx_adopt(zn_tcp_rx_t *rx, zn_tcp_connect_t *t, const zn_identity_t *i) { (void)rx;(void)t;(void)i; return ZN_STATUS_STALE; }

void zn_tcp_tx_init(zn_tcp_tx_t *tx) { memset(tx, 0, sizeof *tx); }
uint32_t zn_tcp_tx_sent(zn_tcp_tx_t *tx, struct tcp_pcb *pcb, uint16_t len) { (void)tx;(void)pcb;(void)len; return 0; }
uint32_t zn_tcp_tx_poll(zn_tcp_tx_t *tx, struct tcp_pcb *pcb) { (void)tx;(void)pcb; return 0; }

void zn_tcp_close_init(zn_tcp_close_t *c) { memset(c, 0, sizeof *c); }
uint32_t zn_tcp_close_poll(zn_tcp_close_t *c, uint32_t now) { (void)c;(void)now; return 0; }
uint32_t zn_tcp_close_reset(zn_tcp_close_t *c, uint32_t e) { (void)c;(void)e; return 0; }
uint32_t zn_tcp_close_cuts;
uint32_t zn_tcp_close_cut(zn_tcp_close_t *c) { (void)c; zn_tcp_close_cuts++; return 0; }
uint32_t zn_tcp_close_interface(zn_tcp_close_t *c, uint32_t e) { (void)c;(void)e; return 0; }
zn_status_t zn_tcp_close_stream(zn_tcp_close_t *c, zn_tcp_rx_t *rx, const zn_identity_t *i, uint32_t now, uint32_t timeout) { (void)c;(void)rx;(void)i;(void)now;(void)timeout; return ZN_STATUS_OK; }

zn_status_t zn_tls_client_start(zn_tls_client_t *c, const zn_tls_client_params_t *p) { (void)c;(void)p; return ZN_STATUS_IO; }
zn_status_t zn_tls_client_handshake(zn_tls_client_t *c) { (void)c; return ZN_STATUS_IO; }
zn_status_t zn_tls_client_write(zn_tls_client_t *c, const void *b, size_t l, size_t *w) { (void)c;(void)b;(void)l;(void)w; return ZN_STATUS_IO; }
zn_status_t zn_tls_client_read(zn_tls_client_t *c, void *b, size_t l, size_t *n) { (void)c;(void)b;(void)l;(void)n; return ZN_STATUS_IO; }
uint8_t zn_tls_client_eof(const zn_tls_client_t *c) { (void)c; return 0; }
void zn_tls_client_free(zn_tls_client_t *c) { (void)c; }

void zt_clear(zt_anchor_t *a) { (void)a; }
zt_result_t zt_current(const zt_anchor_t *a) { (void)a; return ZT_MISSING; }
zt_result_t zt_load(zt_anchor_t *a) { (void)a; return ZT_MISSING; }
zpv_result_t zpv_attach(mp_obj_t v) { (void)v; return ZPV_OK; }
void zpv_detach(void) {}

void znlg_bind(const znlg_service_t *s, void *c) { (void)s;(void)c; }
void znlg_shutdown(void) {}
void znlg_reset(void) {}
void znlg_owner_stopped(uint8_t slot, uint32_t gen) { (void)slot;(void)gen; }
int znlg_notify(uint8_t slot, uint32_t gen, uint32_t op, uint16_t kind, uint32_t arg) { (void)slot;(void)gen;(void)op;(void)kind;(void)arg; return 0; }
void znh_reset(void) {}
void znh_service_started(void) {}
void znh_service_stopped(void) {}
void znh_step(void) {}
void zwn_init(const zwn_rules_t *r) { (void)r; }
void zwn_attach(const zwn_service_t *s) { (void)s; }
void zwn_reset(void) {}
uint32_t znl_epoch(void) { return 1; }
uint32_t zeniba_sv_occupant(uint8_t slot) { (void)slot; return 0; }

/* znx C ABI stubs other than station (real Rust) */
int32_t znx_xfer_validate(const uint8_t *u, uint32_t ul, int32_t b, int32_t d, int32_t i, const uint8_t **m) { (void)u;(void)ul;(void)b;(void)d;(void)i;(void)m; return -1; }
int32_t znx_xfer_open(uint32_t s, uint32_t g, uint32_t ve, const uint8_t *u, uint32_t ul, int32_t b, int32_t d, int32_t i, uint32_t cc, uint32_t op, uint32_t now, void *out, const uint8_t **m) { (void)s;(void)g;(void)ve;(void)u;(void)ul;(void)b;(void)d;(void)i;(void)cc;(void)op;(void)now;(void)out;(void)m; return -1; }
int32_t znx_xfer_find(uint32_t s, uint32_t g, uint32_t id, void *out) { (void)s;(void)g;(void)id;(void)out; return -1; }
int32_t znx_xfer_live(uint32_t i, uint32_t q, void *out) { (void)i;(void)q;(void)out; return -1; }
int32_t znx_xfer_read(uint32_t i, uint32_t q, uint8_t *b, uint32_t l) { (void)i;(void)q;(void)b;(void)l; return -1; }
int32_t znx_xfer_close(uint32_t i, uint32_t q) { (void)i;(void)q; return -1; }
int32_t znx_xfer_header(uint32_t i, uint32_t q, const uint8_t *n, uint32_t nl, uint8_t *o, uint32_t c) { (void)i;(void)q;(void)n;(void)nl;(void)o;(void)c; return -1; }
void znx_xfer_owner_stopped(uint32_t s, uint32_t g) { (void)s;(void)g; }
void znx_xfer_shutdown(void) {}
uint32_t znx_xfer_reset(void) { return 0; }
void znx_xfer_poll(int32_t l, uint32_t n) { (void)l;(void)n; }
void znx_xfer_interrupt(uint32_t *e) { (void)e; }
uint32_t znx_xfer_live_count(void) { return 0; }

void znx_time_reset(void) {}
uint32_t znx_time_wait_ms(void *c, uint32_t n) { (void)c;(void)n; return 0; }
int znx_time_query(void *c, uint16_t p, uint32_t n, uint32_t *id, uint32_t *w) { (void)c;(void)p;(void)n;(void)id;(void)w; return -1; }
uint32_t znx_time_poll(void *c, uint32_t n, int d) { (void)c;(void)n;(void)d; return 0; }
void znx_time_lookup_refused(void *c, uint32_t id, uint32_t e) { (void)c;(void)id;(void)e; }
void znx_time_lookup_failed(void *c, uint32_t id, uint32_t e, uint32_t n) { (void)c;(void)id;(void)e;(void)n; }
bool znx_time_resolved(void *c, uint32_t id, uint32_t a, const uint8_t k[8], uint32_t n, uint8_t *r) { (void)c;(void)id;(void)a;(void)k;(void)n;(void)r; return false; }
void znx_time_io_failed(void *c, uint32_t id, uint32_t e, uint32_t n) { (void)c;(void)id;(void)e;(void)n; }
void znx_time_datagram(void *c, uint32_t id, uint32_t a, uint16_t p, const uint8_t *d, uint32_t l, uint32_t n) { (void)c;(void)id;(void)a;(void)p;(void)d;(void)l;(void)n; }
void znx_time_cancel(void *c, uint32_t id) { (void)c;(void)id; }
void znx_time_link_ended(void *c, uint8_t l) { (void)c;(void)l; }
void znx_time_shutdown(void *c) { (void)c; }
bool znx_time_running(void *c, uint32_t id) { (void)c;(void)id; return false; }
bool znx_time_result(void *c, uint32_t id, uint8_t *code, uint32_t *d) { (void)c;(void)id;(void)code;(void)d; return false; }
bool znx_time_utc(void *c, uint32_t id, uint32_t n, uint32_t *s) { (void)c;(void)id;(void)n;(void)s; return false; }
bool znx_time_rtt_ms(void *c, uint32_t id, int32_t *r) { (void)c;(void)id;(void)r; return false; }
bool znx_time_ignored(void *c, uint32_t id, uint32_t *n) { (void)c;(void)id;(void)n; return false; }

void znx_scan_reinit(void) {}
int32_t znx_scan_request(void *c, int p, const zn_scan_station_t *s, int b, uint32_t *r) { (void)c;(void)p;(void)s;(void)b;(void)r; return -1; }
void znx_scan_started(void *c, uint32_t r, int32_t rc, int32_t e, uint32_t t, const zn_scan_station_t *s, zn_scan_effects_t *f) { (void)c;(void)r;(void)rc;(void)e;(void)t;(void)s;(void)f; }
void znx_scan_ended(void *c, uint32_t t, int32_t o, const zn_scan_station_t *s, zn_scan_effects_t *f) { (void)c;(void)t;(void)o;(void)s;(void)f; }
void znx_scan_cancel(void *c, uint32_t r, const zn_scan_station_t *s, zn_scan_effects_t *f) { (void)c;(void)r;(void)s;(void)f; }
void znx_scan_reset(void *c, const zn_scan_station_t *s, zn_scan_effects_t *f) { (void)c;(void)s;(void)f; }
int32_t znx_scan_state(void *c, uint32_t r, uint32_t *t, int32_t *e) { (void)c;(void)r;(void)t;(void)e; return -1; }
uint32_t znx_scan_running(void *c) { (void)c; return 0; }
uint32_t zno_port_lock(void) { return 0; }
void zno_port_unlock(uint32_t s) { (void)s; }
bool zno_watching(uint8_t slot, uint32_t gen, uint32_t *h) { (void)slot;(void)gen;(void)h; return false; }
int zo_signal(uint32_t h) { (void)h; return 0; }

/* The Settings rules are only referenced by zns_vm_start in the harness. */
void znx_wifi_reset(void) {}
void znx_wifi_attach(const void *s) { (void)s; }
void znx_wifi_load(int c, zwn_summary_t *o) { (void)c;(void)o; }
int znx_wifi_valid(int w, const uint8_t *t, size_t n) { (void)w;(void)t;(void)n; return 0; }
int znx_wifi_save(const uint8_t *s, size_t sl, const uint8_t *k, size_t kl, int sel, zwn_summary_t *o, zwn_err_t *e) { (void)s;(void)sl;(void)k;(void)kl;(void)sel;(void)o;(void)e; return 0; }
int znx_wifi_select(const uint8_t *s, size_t sl, zwn_summary_t *o, zwn_err_t *e) { (void)s;(void)sl;(void)o;(void)e; return 0; }
int znx_wifi_forget(const uint8_t *s, size_t sl, zwn_summary_t *o, zwn_err_t *e) { (void)s;(void)sl;(void)o;(void)e; return 0; }
int znx_wifi_replace(const uint8_t *old, size_t ol, const uint8_t *s, size_t sl, const uint8_t *k, size_t kl, int sel, zwn_summary_t *o, zwn_err_t *e) { (void)old;(void)ol;(void)s;(void)sl;(void)k;(void)kl;(void)sel;(void)o;(void)e; return 0; }
int znx_wifi_edit(const uint8_t *s, size_t sl, const uint8_t *ns, size_t nl, const uint8_t *k, size_t kl, zwn_summary_t *o, zwn_err_t *e) { (void)s;(void)sl;(void)ns;(void)nl;(void)k;(void)kl;(void)o;(void)e; return 0; }
int znx_wifi_start(zwn_err_t *e) { (void)e; return 0; }
void znx_wifi_reconnect(zwn_outcome_t *o) { (void)o; }
uint32_t znx_wifi_request(void) { return 0; }
int znx_wifi_result(uint32_t n, zwn_outcome_t *o) { (void)n;(void)o; return 0; }
int znx_wifi_poll(zwn_op_t *o) { (void)o; return 0; }
int znx_wifi_join_network(const uint8_t *s, size_t sl, const uint8_t *k, size_t kl, int save, const uint8_t *r, size_t rl, int discard, uint32_t timeout_ms, zwn_trial_t *o, zwn_err_t *e) { (void)s;(void)sl;(void)k;(void)kl;(void)save;(void)r;(void)rl;(void)discard;(void)timeout_ms;(void)o;(void)e; return 0; }
int znx_wifi_cancel_join(zwn_trial_t *o, zwn_err_t *e) { (void)o;(void)e; return 0; }
int znx_wifi_trial(zwn_trial_t *o) { (void)o; return 0; }
int znx_wifi_disable(zwn_disabled_t *o, zwn_err_t *e) { (void)o;(void)e; return 0; }
int znx_wifi_forget_network(const uint8_t *s, size_t sl, zwn_forgot_t *o, zwn_err_t *e) { (void)s;(void)sl;(void)o;(void)e; return 0; }
int znx_wifi_forget_all(int c, zwn_forgot_t *o, zwn_err_t *e) { (void)c;(void)o;(void)e; return 0; }
int znx_wifi_source(void) { return 0; }
