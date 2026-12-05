// SPDX-License-Identifier: Apache-2.0
//
// Draws the board-services clock screen into a 160 x 120 RGB565 framebuffer.
// Device independent, so host tests can render and inspect it.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "zb_time.h"

#ifdef __cplusplus
extern "C" {
#endif

#define ZB_GLYPH_W 5
#define ZB_GLYPH_H 7

void zb_fill_rect(uint16_t *fb, int x, int y, int w, int h, uint16_t color);
// Draws text with a 5 x 7 font at the given integer scale. Unknown characters
// render as a filled box. Pixels outside the framebuffer are dropped.
// Returns the advance width in pixels.
int zb_draw_text(uint16_t *fb, int x, int y, const char *text, int scale, uint16_t color);
int zb_text_width(const char *text, int scale);

typedef struct {
    zb_time_t time;
    zb_rtc_status_t rtc;
    uint8_t buttons_held;     // ZB_BUTTON_* mask
    uint8_t last_pressed;     // ZB_BUTTON_* bit of the most recent press, 0 if none
    uint32_t presses;         // presses handled so far
    uint32_t presses_busy;    // presses handled while a frame transfer was active
    uint32_t frames;          // frames presented so far
} zb_clockface_t;

void zb_clockface_render(uint16_t *fb, const zb_clockface_t *state);

#ifdef __cplusplus
}
#endif
