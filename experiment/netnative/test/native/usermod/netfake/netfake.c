// SPDX-License-Identifier: Apache-2.0
//
// See netfake.h.
#include "netfake.h"

// Separate globals, so AddressSanitizer puts a redzone right after each
// buffer and catches a write one byte past the end.
static uint8_t nf_tx_buf[NF_PORT_CAP];
static uint8_t nf_rx_buf[NF_PORT_CAP];

struct ring {
    uint8_t *buf;
    size_t head; // next byte to read
    size_t len; // bytes stored
};

static struct ring nf_tx = {nf_tx_buf, 0, 0};
static struct ring nf_rx = {nf_rx_buf, 0, 0};
static uint32_t nf_clock;
static int nf_fail;
static unsigned nf_bug;

void nf_reset(void) {
    for (size_t i = 0; i < NF_PORT_CAP; i++) {
        nf_tx_buf[i] = 0;
        nf_rx_buf[i] = 0;
    }
    nf_tx.head = nf_tx.len = 0;
    nf_rx.head = nf_rx.len = 0;
    nf_clock = 0;
    nf_fail = 0;
    nf_bug = NF_DEFECT_NONE;
}

int nf_defect(unsigned defect) {
    if (defect >= NF_DEFECT_COUNT) {
        return -1;
    }
    nf_bug = defect;
    return 0;
}

uint32_t nf_now(void) {
    return nf_clock;
}

void nf_set(uint32_t ms) {
    nf_clock = ms;
}

void nf_advance(uint32_t ms) {
    if (nf_bug == NF_DEFECT_CLOCK_SATURATES && ms > UINT32_MAX - nf_clock) {
        nf_clock = UINT32_MAX;
        return;
    }
    if (nf_bug == NF_DEFECT_SHIFT_OVERFLOW) {
        // Undefined: the shift count equals the width. UBSan stops here.
        volatile unsigned width = 32;
        ms += 1u << width;
    }
    nf_clock += ms; // unsigned, wraps by definition
}

int32_t nf_elapsed(uint32_t since) {
    uint32_t d = nf_clock - since;
    // Two's complement without relying on an implementation-defined cast.
    return d <= INT32_MAX ? (int32_t)d : -(int32_t)(UINT32_MAX - d) - 1;
}

void nf_fail_next(int err) {
    nf_fail = err > 0 ? err : 0;
}

static size_t ring_put(struct ring *r, const uint8_t *data, size_t len) {
    size_t room = NF_PORT_CAP - r->len;
    size_t n = len < room ? len : room;
    for (size_t i = 0; i < n; i++) {
        r->buf[(r->head + r->len + i) % NF_PORT_CAP] = data[i];
    }
    r->len += n;
    if (nf_bug == NF_DEFECT_RING_OVERRUN && n < len) {
        // Stores the first rejected byte one past the end of the buffer.
        r->buf[NF_PORT_CAP] = data[n];
    }
    return n;
}

static size_t ring_get(struct ring *r, uint8_t *buf, size_t len) {
    size_t n = len < r->len ? len : r->len;
    for (size_t i = 0; i < n; i++) {
        buf[i] = r->buf[(r->head + i) % NF_PORT_CAP];
    }
    r->head = (r->head + n) % NF_PORT_CAP;
    r->len -= n;
    return n;
}

static int take_fail(void) {
    int err = nf_fail;
    nf_fail = 0;
    return err;
}

int nf_write(const uint8_t *data, size_t len) {
    int err = take_fail();
    if (err) {
        return -err;
    }
    size_t n = ring_put(&nf_tx, data, len);
    if (nf_bug == NF_DEFECT_WRITE_OVERCOUNTS && n < len) {
        n++;
    }
    return (int)n;
}

int nf_read(uint8_t *buf, size_t len) {
    int err = take_fail();
    if (err) {
        return -err;
    }
    if (nf_bug == NF_DEFECT_READ_LOSES_BYTE && nf_rx.len > 0) {
        uint8_t lost;
        ring_get(&nf_rx, &lost, 1);
    }
    return (int)ring_get(&nf_rx, buf, len);
}

size_t nf_peer_send(const uint8_t *data, size_t len) {
    return ring_put(&nf_rx, data, len);
}

size_t nf_peer_recv(uint8_t *buf, size_t len) {
    return ring_get(&nf_tx, buf, len);
}

size_t nf_tx_pending(void) {
    return nf_tx.len;
}

size_t nf_rx_pending(void) {
    return nf_rx.len;
}
