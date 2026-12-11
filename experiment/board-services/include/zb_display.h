// SPDX-License-Identifier: Apache-2.0
//
// Tufty 2350 display service: ST7789 over the vendor 8-bit parallel PIO
// program, 160 x 120 RGB565 source with 2 x 2 pixel doubling, presented
// asynchronously so the caller keeps running while a frame is on the wire.
//
// Threading: call every function from the core that called zb_display_init.
// The DMA completion and tearing-effect interrupts are enabled on that core.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "zb_frame.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    ZB_DISPLAY_OK = 0,
    ZB_DISPLAY_BUSY = 1,          // a frame is pending or on the wire
    ZB_DISPLAY_NOT_INITIALIZED = 2,
    ZB_DISPLAY_NO_RESOURCES = 3,  // no free state machine, program space or DMA channel
} zb_display_status_t;

typedef enum {
    ZB_PRESENT_NOW = 0,
    // Start the frame on the next rising edge of TE (GPIO21), as the vendor
    // driver does. If no edge arrives within the TE timeout the frame starts
    // anyway and the timeout is counted, so an unknown TE polarity cannot hang
    // the caller.
    ZB_PRESENT_VSYNC = 1,
} zb_present_mode_t;

#define ZB_DISPLAY_TE_TIMEOUT_US 50000u

// Hardware the service claimed, for diagnostics and for the integrator.
typedef struct {
    uint8_t pio_index;        // 1: same block as the vendor driver
    uint8_t sm;
    uint8_t program_offset;
    uint8_t gpio_base;        // 16, so the block reaches GPIO32..39
    int8_t dma_channel;
    uint8_t dma_irq_index;    // 1: DMA_IRQ_1, shared handler
    uint8_t irq_core;         // core that took the DMA and TE interrupts
    uint8_t pwm_slice;        // backlight slice of GPIO26
    uint32_t pio_clkdiv_x256; // PIO clock divider in 1/256 units
    uint32_t sys_clk_hz;      // at init
} zb_display_resources_t;

typedef struct {
    uint32_t frames;               // completed frames
    uint32_t last_frame_us;        // start of RAMWR to final DMA completion
    uint32_t min_frame_us;
    uint32_t max_frame_us;
    uint64_t total_frame_us;
    uint32_t max_refill_us;        // longest column conversion inside the DMA interrupt
    uint64_t total_refill_us;
    uint32_t max_te_wait_us;       // present call to frame start in VSYNC mode
    uint32_t te_waits;
    uint32_t te_timeouts;
    uint32_t busy_rejections;      // zb_display_present calls refused with BUSY
} zb_display_stats_t;

// The first successful call claims and sets up the hardware; after a
// ZB_DISPLAY_NO_RESOURCES the next call tries again. Later calls only start
// the backlight again at the boot level, which a MicroPython soft reset stops.
zb_display_status_t zb_display_init(void);
// Framebuffer readiness: true when nothing is pending or on the wire, so the
// caller may draw and present. False while waiting for TE, while streaming,
// and before a successful init. Use zb_display_state to tell those apart.
bool zb_display_ready(void);

// Current state, and in *frame_seq (if not NULL) the number of frames started
// so far. Two samples with the same frame_seq and both STREAMING lie within
// one transfer.
zb_display_state_t zb_display_state(uint32_t *frame_seq);

// The state above plus DMA evidence: the chunk completion count and whether
// the display DMA channel is busy, all read in one interrupt-masked section.
void zb_display_sample(zb_display_sample_t *out);

// The framebuffer the clock and applications draw into. Do not write it while
// zb_display_ready() is false: the DMA interrupt is still reading it.
uint16_t *zb_display_framebuffer(void);

// Starts presenting the framebuffer. Returns BUSY without side effects when
// the previous frame is not finished.
zb_display_status_t zb_display_present(zb_present_mode_t mode);

// Handles the TE timeout fallback. Call from the main loop while a VSYNC
// present is pending. Cheap when nothing is pending.
void zb_display_poll(void);

// Blocks until the current frame, if any, has finished.
void zb_display_wait(void);

// 0 turns the backlight off. 1..255 maps onto the vendor gamma curve with the
// vendor minimum duty.
void zb_display_set_backlight(uint8_t brightness);

void zb_display_get_resources(zb_display_resources_t *out);
void zb_display_get_stats(zb_display_stats_t *out);
void zb_display_reset_stats(void);

#ifdef __cplusplus
}
#endif
