// SPDX-License-Identifier: Apache-2.0
//
// Draws the board-services clock screen into a 160 x 120 RGB565 framebuffer.
// Device independent, so host tests can render and inspect it.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "zb_frame.h"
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

// Where the display was while a button event was handled, from one display
// sample taken before the input poll and one taken after the event was
// counted.
typedef enum {
    ZB_PRESS_DISPLAY_OFF = 0,  // display not initialized, or init failed
    ZB_PRESS_IDLE = 1,
    ZB_PRESS_WAIT_TE = 2,      // a present was pending, nothing on the wire
    // Both samples inside the same frame transfer, and the DMA engine shows
    // it: the channel was busy at both samples, or chunks completed between
    // them.
    ZB_PRESS_STREAMING = 3,
    ZB_PRESS_MIXED = 4,        // the display changed state or frame between the samples
    // Both samples inside the same frame transfer by state, but the DMA engine
    // was idle at a sample and no chunk completed in between, as in the gap
    // before the completion interrupt restarts the channel or a stalled
    // transfer. Not counted as handled during a transfer.
    ZB_PRESS_UNCONFIRMED = 5,
    ZB_PRESS_CONTEXTS = 6,
} zb_press_context_t;

zb_press_context_t zb_press_context(const zb_display_sample_t *before,
                                    const zb_display_sample_t *after);
const char *zb_press_context_name(zb_press_context_t context);

typedef struct {
    zb_time_t time;
    zb_rtc_status_t rtc;
    uint8_t buttons_held;     // ZB_BUTTON_* mask
    uint8_t last_pressed;     // ZB_BUTTON_* bit of the most recent press, 0 if none
    uint32_t presses;         // presses handled so far
    // The same presses split by zb_press_context_t. Only ZB_PRESS_STREAMING
    // counts as handled during a frame transfer.
    uint32_t presses_by_context[ZB_PRESS_CONTEXTS];
    uint32_t frames;          // frames presented so far
} zb_clockface_t;

// Adds the presses in the pressed mask to presses and to the given context.
void zb_clockface_count_presses(zb_clockface_t *state, uint8_t pressed,
                                zb_press_context_t context);
void zb_clockface_render(uint16_t *fb, const zb_clockface_t *state);

#ifdef __cplusplus
}
#endif
