// SPDX-License-Identifier: Apache-2.0
//
// Host test of lwip_tcp_send() as the P07 image links it: the pinned
// extmod/modlwip.c with c/modlwip-nonblocking-send.patch applied. The build
// cuts the function and its two error-check macros out of the patched file
// into lwip_tcp_send.inc, so this test runs the exact source the image
// compiles, against a scripted lwIP.
//
// A non-blocking socket whose tcp_write() fails with ERR_MEM must return
// EAGAIN after one attempt, without mp_hal_delay_ms(). Blocking and timed
// sockets keep the vendor's retry loop. Run by the network-service-tests
// check.
#include <assert.h>
#include <stdint.h>
#include <stdio.h>

typedef uint8_t byte;
typedef uintptr_t mp_uint_t;
typedef int8_t err_t;
typedef uint16_t u16_t;

#define MP_STREAM_ERROR ((mp_uint_t)-1)
#define MP_EAGAIN 11
#define MP_ETIMEDOUT 110
#define MP_ENOMEM 12
#define MP_ECONNRESET 104
#define MIN(a, b) ((a) < (b) ? (a) : (b))

#define ERR_OK 0
#define ERR_MEM -1
#define ERR_RST -9
#define TCP_WRITE_FLAG_COPY 0x01

#define STATE_CONNECTING 2
#define STATE_CONNECTED 3

static const int8_t error_lookup_table[] = {
    0, MP_ENOMEM, 0, 0, 0, 0, 0, 0, 0, MP_ECONNRESET,
};

struct tcp_pcb {
    int unused;
};

typedef struct {
    int state;
    mp_uint_t timeout;  // ms; 0 non-blocking, (mp_uint_t)-1 blocking
    union {
        struct tcp_pcb *tcp;
    } pcb;
} lwip_socket_obj_t;

// Scripted lwIP.
static int lock_depth;
static int lock_errors;
static u16_t sndbuf;
static int write_mem_left;  // tcp_write() calls that still fail with ERR_MEM
static err_t output_result;
static int n_write, n_output, n_nagle, n_delay, n_poll;
static mp_uint_t now_ms;

#define MICROPY_PY_LWIP_ENTER lock_enter();
#define MICROPY_PY_LWIP_REENTER lock_enter();
#define MICROPY_PY_LWIP_EXIT lock_exit();

static void lock_enter(void) {
    if (lock_depth++ != 0) {
        lock_errors++;
    }
}

static void lock_exit(void) {
    if (--lock_depth != 0) {
        lock_errors++;
    }
}

static u16_t tcp_sndbuf(struct tcp_pcb *pcb) {
    (void)pcb;
    return sndbuf;
}

static err_t tcp_write(struct tcp_pcb *pcb, const void *data, u16_t len, uint8_t flags) {
    (void)pcb;
    (void)data;
    (void)len;
    (void)flags;
    if (lock_depth != 1) {
        lock_errors++;
    }
    n_write++;
    if (write_mem_left) {
        write_mem_left--;
        return ERR_MEM;
    }
    return ERR_OK;
}

static err_t tcp_output(struct tcp_pcb *pcb) {
    (void)pcb;
    n_output++;
    return output_result;
}

static err_t tcp_output_nagle(struct tcp_pcb *pcb) {
    (void)pcb;
    n_nagle++;
    return ERR_OK;
}

static void mp_hal_delay_ms(mp_uint_t ms) {
    if (lock_depth != 0) {
        lock_errors++;
    }
    n_delay++;
    now_ms += ms;
}

static mp_uint_t mp_hal_ticks_ms(void) {
    return now_ms;
}

static void poll_sockets(void) {
    n_poll++;
    now_ms += 1;
}

#include "lwip_tcp_send.inc"

static struct tcp_pcb pcb;
static const byte data[100];

static lwip_socket_obj_t sock(mp_uint_t timeout) {
    lwip_socket_obj_t s = {STATE_CONNECTED, timeout, {&pcb}};
    sndbuf = 1000;
    write_mem_left = 0;
    output_result = ERR_OK;
    n_write = n_output = n_nagle = n_delay = n_poll = 0;
    now_ms = 0;
    lock_depth = lock_errors = 0;
    return s;
}

// The reviewed blocker: queue pressure (tcp_write ERR_MEM with send buffer
// space left) on a non-blocking socket used to spin 200 x 50 ms on core 0.
static void test_nonblocking_err_mem_is_eagain(void) {
    lwip_socket_obj_t s = sock(0);
    write_mem_left = 1000;
    int err = 0;
    mp_uint_t r = lwip_tcp_send(&s, data, sizeof(data), &err);
    assert(r == MP_STREAM_ERROR);
    assert(err == MP_EAGAIN);
    assert(n_write == 1);
    assert(n_output == 1);  // queued segments are still pushed out
    assert(n_delay == 0);
    assert(now_ms == 0);
    assert(lock_depth == 0 && lock_errors == 0);
    // Pressure gone: the same bytes go out on the retry.
    write_mem_left = 0;
    r = lwip_tcp_send(&s, data, sizeof(data), &err);
    assert(r == sizeof(data));
    assert(n_write == 2 && n_nagle == 1 && n_delay == 0);
    assert(lock_depth == 0 && lock_errors == 0);
}

static void test_nonblocking_full_sndbuf_is_eagain(void) {
    lwip_socket_obj_t s = sock(0);
    sndbuf = 0;
    int err = 0;
    assert(lwip_tcp_send(&s, data, sizeof(data), &err) == MP_STREAM_ERROR);
    assert(err == MP_EAGAIN);
    assert(n_write == 0 && n_delay == 0 && n_poll == 0);
    assert(lock_depth == 0 && lock_errors == 0);
}

static void test_nonblocking_output_error_is_reported(void) {
    lwip_socket_obj_t s = sock(0);
    write_mem_left = 1;
    output_result = ERR_RST;
    int err = 0;
    assert(lwip_tcp_send(&s, data, sizeof(data), &err) == MP_STREAM_ERROR);
    assert(err == MP_ECONNRESET);
    assert(n_write == 1 && n_delay == 0);
    assert(lock_depth == 0 && lock_errors == 0);
}

static void test_nonblocking_partial_write(void) {
    lwip_socket_obj_t s = sock(0);
    sndbuf = 40;
    int err = 0;
    assert(lwip_tcp_send(&s, data, sizeof(data), &err) == 40);
    assert(lock_depth == 0 && lock_errors == 0);
}

static void test_error_state_is_reported(void) {
    lwip_socket_obj_t s = sock(0);
    s.state = ERR_RST;
    int err = 0;
    assert(lwip_tcp_send(&s, data, sizeof(data), &err) == MP_STREAM_ERROR);
    assert(err == MP_ECONNRESET);
    assert(n_write == 0 && lock_depth == 0 && lock_errors == 0);
}

// Other callers keep the vendor behaviour: blocking and timed sockets wait
// for queue space in 50 ms steps, at most 200 times.
static void test_blocking_retries_then_succeeds(void) {
    lwip_socket_obj_t s = sock((mp_uint_t)-1);
    write_mem_left = 3;
    int err = 0;
    assert(lwip_tcp_send(&s, data, sizeof(data), &err) == sizeof(data));
    assert(n_write == 4 && n_delay == 3 && now_ms == 150);
    assert(lock_depth == 0 && lock_errors == 0);
}

// The vendor loop stops after 200 attempts (10 s). Its last tcp_output()
// result then stands in for the write, so the call reports the bytes as sent.
// That is unchanged vendor behaviour; the service never uses blocking sockets.
static void test_blocking_stops_after_200(void) {
    lwip_socket_obj_t s = sock((mp_uint_t)-1);
    write_mem_left = 100000;
    int err = 0;
    assert(lwip_tcp_send(&s, data, sizeof(data), &err) == sizeof(data));
    assert(n_write == 200 && n_delay == 200 && now_ms == 10000);
    assert(lock_depth == 0 && lock_errors == 0);
}

static void test_timed_socket_keeps_retry(void) {
    lwip_socket_obj_t s = sock(1000);
    write_mem_left = 2;
    int err = 0;
    assert(lwip_tcp_send(&s, data, sizeof(data), &err) == sizeof(data));
    assert(n_write == 3 && n_delay == 2);
    assert(lock_depth == 0 && lock_errors == 0);
}

int main(void) {
    test_nonblocking_err_mem_is_eagain();
    test_nonblocking_full_sndbuf_is_eagain();
    test_nonblocking_output_error_is_reported();
    test_nonblocking_partial_write();
    test_error_state_is_reported();
    test_blocking_retries_then_succeeds();
    test_blocking_stops_after_200();
    test_timed_socket_keeps_retry();
    printf("host_lwip_send: 8 tests passed\n");
    return 0;
}
