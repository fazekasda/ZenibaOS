// SPDX-License-Identifier: Apache-2.0
//
// Device-independent part of the Tufty display path: converting a 160 x 120
// RGB565 framebuffer into the column stream the ST7789 expects, with 2 x 2
// pixel doubling. Host tests exercise this file directly.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

// Application framebuffer: landscape, row-major, native-endian RGB565.
#define ZB_LORES_WIDTH 160u
#define ZB_LORES_HEIGHT 120u
#define ZB_LORES_PIXELS (ZB_LORES_WIDTH * ZB_LORES_HEIGHT)

// Panel: 320 x 240 landscape. The ST7789 GRAM is mounted rotated, so the
// stream is sent as 320 panel columns of 240 pixels each, left to right,
// top to bottom within a column. This matches the vendor driver at
// tufty2350 v3.1.1 modules/c/st7789/st7789.cpp.
#define ZB_PANEL_WIDTH 320u
#define ZB_PANEL_HEIGHT 240u

// One source column becomes two identical panel columns: 480 pixels,
// 960 bytes on the wire.
#define ZB_CHUNK_PIXELS (2u * ZB_PANEL_HEIGHT)
#define ZB_CHUNK_BYTES (ZB_CHUNK_PIXELS * 2u)
#define ZB_CHUNKS_PER_FRAME ZB_LORES_WIDTH

// What the display service is doing. Device independent so host tests can
// classify bench events.
typedef enum {
    ZB_DISPLAY_STATE_OFF = 0,        // not initialized, or init failed
    ZB_DISPLAY_STATE_IDLE = 1,       // nothing pending, framebuffer free
    ZB_DISPLAY_STATE_WAIT_TE = 2,    // present accepted, waiting for TE; nothing on the wire
    ZB_DISPLAY_STATE_STREAMING = 3,  // RAMWR sent, DMA streaming the frame until its last byte
} zb_display_state_t;

const char *zb_display_state_name(zb_display_state_t state);

// One sample of the display path, taken with interrupts masked. state and
// frame_seq come from the service; chunks_done and dma_busy come from the DMA
// engine, so they show bytes actually moving rather than a state flag.
typedef struct {
    zb_display_state_t state;
    uint32_t frame_seq;    // frames started so far
    uint32_t chunks_done;  // DMA chunk completions so far, across all frames
    bool dma_busy;         // the display DMA channel had a transfer in progress
} zb_display_sample_t;

static inline uint16_t zb_rgb565(uint8_t r, uint8_t g, uint8_t b) {
    return (uint16_t)(((r & 0xf8u) << 8) | ((g & 0xfcu) << 3) | (b >> 3));
}

// Writes source column x of fb into out (ZB_CHUNK_PIXELS entries) as
// big-endian RGB565 with every pixel doubled vertically, followed by the
// same 240 pixels again for the horizontally doubled neighbour column. out
// needs only the 2-byte alignment of uint16_t.
void zb_convert_column(const uint16_t *fb, unsigned x, uint16_t *out);

// Double-buffered conversion of one frame. The DMA engine streams one buffer
// while the other is refilled. The caller drives it like this:
//
//   zb_stream_begin(&s, fb, a, b);     // converts columns 0 and 1
//   start_dma(zb_stream_next(&s));     // column 0
//   on every DMA completion:
//     p = zb_stream_next(&s);          // already converted, or NULL at the end
//     if (p) { start_dma(p); zb_stream_refill(&s); }
//
// zb_stream_refill converts the next unconverted column into the buffer that
// just finished, never into the one in flight.
typedef struct {
    const uint16_t *fb;
    uint16_t *buf[2];
    uint16_t sent;          // chunks handed out by zb_stream_next
    uint16_t converted;     // columns converted so far
    int8_t in_flight;       // buffer index handed out last, -1 before start/after end
    int8_t free_buf;        // buffer available to zb_stream_refill, -1 if none
} zb_stream_t;

void zb_stream_begin(zb_stream_t *s, const uint16_t *fb, uint16_t *buf0, uint16_t *buf1);
const uint16_t *zb_stream_next(zb_stream_t *s);
void zb_stream_refill(zb_stream_t *s);
bool zb_stream_done(const zb_stream_t *s);

#ifdef __cplusplus
}
#endif
