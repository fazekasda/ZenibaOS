// SPDX-License-Identifier: Apache-2.0
#include "zb_frame.h"

#include <stddef.h>

static inline uint16_t swap16(uint16_t v) {
    return (uint16_t)((v << 8) | (v >> 8));
}

void zb_convert_column(const uint16_t *fb, unsigned x, uint16_t *out) {
    // Same bytes as the vendor LORES path, which writes each vertically
    // doubled pixel with one 32-bit store. Here every store is a uint16_t, so
    // out needs only 2-byte alignment and is never written through an
    // incompatible type. The second half of the chunk repeats the column for
    // horizontal doubling.
    uint16_t *second = out + ZB_PANEL_HEIGHT;
    const uint16_t *src = fb + x;
    for (unsigned y = 0; y < ZB_LORES_HEIGHT; y++) {
        uint16_t p = swap16(src[y * ZB_LORES_WIDTH]);
        out[2u * y] = p;
        out[2u * y + 1u] = p;
        second[2u * y] = p;
        second[2u * y + 1u] = p;
    }
}

void zb_stream_begin(zb_stream_t *s, const uint16_t *fb, uint16_t *buf0, uint16_t *buf1) {
    s->fb = fb;
    s->buf[0] = buf0;
    s->buf[1] = buf1;
    s->sent = 0;
    s->in_flight = -1;
    s->free_buf = -1;
    zb_convert_column(fb, 0, buf0);
    zb_convert_column(fb, 1, buf1);
    s->converted = 2;
}

const uint16_t *zb_stream_next(zb_stream_t *s) {
    if (s->sent >= ZB_CHUNKS_PER_FRAME) {
        s->free_buf = s->in_flight;
        s->in_flight = -1;
        return NULL;
    }
    // Chunk n always lives in buffer n % 2.
    int8_t next = (int8_t)(s->sent & 1u);
    s->free_buf = s->in_flight;
    s->in_flight = next;
    s->sent++;
    return s->buf[next];
}

void zb_stream_refill(zb_stream_t *s) {
    if (s->free_buf < 0 || s->converted >= ZB_CHUNKS_PER_FRAME) {
        return;
    }
    // The freed buffer is the one that will carry the next unconverted column.
    zb_convert_column(s->fb, s->converted, s->buf[s->free_buf]);
    s->converted++;
    s->free_buf = -1;
}

bool zb_stream_done(const zb_stream_t *s) {
    return s->sent >= ZB_CHUNKS_PER_FRAME && s->in_flight < 0;
}

const char *zb_display_state_name(zb_display_state_t state) {
    switch (state) {
    case ZB_DISPLAY_STATE_OFF:
        return "off";
    case ZB_DISPLAY_STATE_IDLE:
        return "idle";
    case ZB_DISPLAY_STATE_WAIT_TE:
        return "wait-te";
    case ZB_DISPLAY_STATE_STREAMING:
        return "streaming";
    }
    return "?";
}
