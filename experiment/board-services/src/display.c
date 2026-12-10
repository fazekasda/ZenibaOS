// SPDX-License-Identifier: Apache-2.0
//
// ST7789 display service for Tufty 2350.
//
// Reused from the vendor driver at tufty2350 v3.1.1 (MIT,
// modules/c/st7789/st7789.cpp and st7789_parallel.pio): the PIO program, which
// this build assembles from the pinned vendor source, the pin assignment, the
// PIO block and GPIO base, the 44 MHz PIO clock cap, the DMA and PIO stall
// handshake, the panel init sequence, the column-major LORES transfer with
// 2 x 2 doubling and the backlight curve.
//
// Changed for ZenibaOS: the source framebuffer is 160 x 120 RGB565 (37.5 KiB)
// instead of a 320 x 240 RGBA8888 buffer (300 KiB), and frames are converted
// column by column inside the DMA completion interrupt instead of in a
// blocking loop, so the caller keeps running while a frame is on the wire. The
// vendor's MicroPython event pump call is gone.
#include "zb_display.h"

#include <math.h>
#include <stddef.h>

#include "hardware/clocks.h"
#include "hardware/dma.h"
#include "hardware/gpio.h"
#include "hardware/irq.h"
#include "hardware/pio.h"
#include "hardware/pwm.h"
#include "hardware/sync.h"
#include "hardware/timer.h"
#include "pico/platform.h"
#include "pico/time.h"
#include "st7789_parallel.pio.h"

// Pins, from the vendor driver. TE is not in pins.csv; st7789.hpp uses 21.
#define PIN_CS 27u
#define PIN_DC 28u
#define PIN_WR 30u
#define PIN_RD 31u
#define PIN_D0 32u
#define PIN_BL 26u
#define PIN_TE 21u

#define DISPLAY_PIO pio1
#define DISPLAY_PIO_INDEX 1u
#define DISPLAY_DMA_IRQ_INDEX 1u
#define MAX_PIO_CLK_HZ (44u * 1000u * 1000u)
#define BACKLIGHT_MIN 8192u
#define BACKLIGHT_DEFAULT 230u

enum {
    CMD_SWRESET = 0x01,
    CMD_SLPOUT = 0x11,
    CMD_INVON = 0x21,
    CMD_DISPON = 0x29,
    CMD_CASET = 0x2A,
    CMD_RASET = 0x2B,
    CMD_RAMWR = 0x2C,
    CMD_TEON = 0x35,
    CMD_MADCTL = 0x36,
    CMD_COLMOD = 0x3A,
    CMD_STE = 0x44,
    CMD_RAMCTRL = 0xB0,
    CMD_PORCTRL = 0xB2,
    CMD_GCTRL = 0xB7,
    CMD_VCOMS = 0xBB,
    CMD_LCMCTRL = 0xC0,
    CMD_VDVVRHEN = 0xC2,
    CMD_VRHS = 0xC3,
    CMD_VDVS = 0xC4,
    CMD_FRCTRL2 = 0xC6,
    CMD_PWCTRL1 = 0xD0,
    CMD_GMCTRP1 = 0xE0,
    CMD_GMCTRN1 = 0xE1,
};

enum {
    MADCTL_ROW_ORDER = 0x80,
    MADCTL_SCAN_ORDER = 0x10,
};

typedef enum {
    STATE_UNINIT = 0,
    STATE_IDLE,
    STATE_WAIT_TE,
    STATE_STREAMING,
} state_t;

static uint16_t framebuffer[ZB_LORES_PIXELS] __attribute__((aligned(4)));
static uint16_t linebuf[2][ZB_CHUNK_PIXELS] __attribute__((aligned(4)));

static volatile state_t state = STATE_UNINIT;
static zb_stream_t stream;
static uint sm;
static int dma_channel = -1;
static zb_display_resources_t resources;
static zb_display_stats_t stats;
static uint32_t frame_start_us;
static uint32_t te_armed_us;
static volatile uint32_t frames_started;
static volatile uint32_t chunks_done;

static inline void wait_pio_stalled(void) {
    uint32_t mask = 1u << (sm + PIO_FDEBUG_TXSTALL_LSB);
    DISPLAY_PIO->fdebug = mask;
    while (!(DISPLAY_PIO->fdebug & mask)) {
        tight_loop_contents();
    }
}

static void configure_dma(bool read_increment) {
    dma_channel_config c = dma_channel_get_default_config((uint)dma_channel);
    channel_config_set_read_increment(&c, read_increment);
    channel_config_set_transfer_data_size(&c, DMA_SIZE_8);
    channel_config_set_bswap(&c, false);
    channel_config_set_dreq(&c, pio_get_dreq(DISPLAY_PIO, sm, true));
    dma_channel_configure((uint)dma_channel, &c, &DISPLAY_PIO->txf[sm], NULL, 0, false);
}

// Init-time transfers only. The channel interrupt is not enabled yet.
static void write_blocking(const void *src, uint32_t len) {
    dma_channel_set_trans_count((uint)dma_channel, len, false);
    dma_channel_set_read_addr((uint)dma_channel, src, true);
    dma_channel_wait_for_finish_blocking((uint)dma_channel);
    wait_pio_stalled();
}

static void command(uint8_t cmd, size_t len, const char *data) {
    gpio_put(PIN_DC, 0);
    gpio_put(PIN_CS, 0);
    write_blocking(&cmd, 1);
    if (data) {
        gpio_put(PIN_DC, 1);
        write_blocking(data, len);
    }
    gpio_put(PIN_CS, 1);
}

static void start_chunk(const uint16_t *chunk) {
    dma_channel_set_trans_count((uint)dma_channel, ZB_CHUNK_BYTES, false);
    dma_channel_set_read_addr((uint)dma_channel, chunk, true);
}

// Runs with interrupts disabled or from an interrupt handler on the owning core.
static void begin_frame(void) {
    // The previous frame's last bytes may still be in the PIO FIFO.
    wait_pio_stalled();
    gpio_put(PIN_DC, 0);
    gpio_put(PIN_CS, 0);
    // A byte written to the 32-bit FIFO is shifted out MSB first, so put the
    // command in every lane, as an 8-bit DMA write would.
    pio_sm_put(DISPLAY_PIO, sm, (uint32_t)CMD_RAMWR * 0x01010101u);
    wait_pio_stalled();
    gpio_put(PIN_DC, 1);

    frame_start_us = time_us_32();
    frames_started++;
    zb_stream_begin(&stream, framebuffer, linebuf[0], linebuf[1]);
    state = STATE_STREAMING;
    start_chunk(zb_stream_next(&stream));
}

static void __isr display_dma_irq(void) {
    if (dma_channel < 0 || !dma_irqn_get_channel_status(DISPLAY_DMA_IRQ_INDEX, (uint)dma_channel)) {
        return;  // another owner's channel on the shared line
    }
    dma_irqn_acknowledge_channel(DISPLAY_DMA_IRQ_INDEX, (uint)dma_channel);
    if (state != STATE_STREAMING) {
        return;
    }
    chunks_done++;
    const uint16_t *next = zb_stream_next(&stream);
    if (next) {
        start_chunk(next);
        uint32_t t0 = time_us_32();
        zb_stream_refill(&stream);
        uint32_t dt = time_us_32() - t0;
        stats.total_refill_us += dt;
        if (dt > stats.max_refill_us) {
            stats.max_refill_us = dt;
        }
        return;
    }
    uint32_t dt = time_us_32() - frame_start_us;
    stats.frames++;
    stats.last_frame_us = dt;
    stats.total_frame_us += dt;
    if (dt > stats.max_frame_us) {
        stats.max_frame_us = dt;
    }
    if (stats.min_frame_us == 0 || dt < stats.min_frame_us) {
        stats.min_frame_us = dt;
    }
    state = STATE_IDLE;
}

static void te_started(void) {
    uint32_t waited = time_us_32() - te_armed_us;
    stats.te_waits++;
    if (waited > stats.max_te_wait_us) {
        stats.max_te_wait_us = waited;
    }
}

static void __isr display_te_irq(void) {
    if (!(gpio_get_irq_event_mask(PIN_TE) & GPIO_IRQ_EDGE_RISE)) {
        return;
    }
    gpio_acknowledge_irq(PIN_TE, GPIO_IRQ_EDGE_RISE);
    gpio_set_irq_enabled(PIN_TE, GPIO_IRQ_EDGE_RISE, false);
    if (state == STATE_WAIT_TE) {
        te_started();
        begin_frame();
    }
}

static void panel_init(void) {
    gpio_init(PIN_DC);
    gpio_set_dir(PIN_DC, GPIO_OUT);
    gpio_init(PIN_CS);
    gpio_set_dir(PIN_CS, GPIO_OUT);
    gpio_put(PIN_CS, 1);
    gpio_init(PIN_TE);

    uint slice = pwm_gpio_to_slice_num(PIN_BL);
    pwm_config cfg = pwm_get_default_config();
    pwm_set_wrap(slice, 65535);
    pwm_init(slice, &cfg, true);
    gpio_set_function(PIN_BL, GPIO_FUNC_PWM);
    zb_display_set_backlight(0);

    command(CMD_SWRESET, 0, NULL);
    sleep_ms(150);

    command(CMD_COLMOD, 1, "\x05");
    command(CMD_PORCTRL, 5, "\x0c\x0c\x00\x33\x33");
    command(CMD_LCMCTRL, 1, "\x2c");
    command(CMD_VDVVRHEN, 1, "\x01");
    command(CMD_VRHS, 1, "\x0f");
    command(CMD_VDVS, 1, "\x20");
    command(CMD_PWCTRL1, 2, "\xa4\xa1");
    command(CMD_FRCTRL2, 1, "\x0f");
    command(CMD_RAMCTRL, 2, "\x00\xc0");
    command(CMD_GCTRL, 1, "\x35");
    command(CMD_VCOMS, 1, "\x1b");
    command(CMD_GMCTRP1, 14, "\xF0\x00\x06\x04\x05\x05\x31\x44\x48\x36\x12\x12\x2B\x34");
    command(CMD_GMCTRN1, 14, "\xF0\x0B\x0F\x0F\x0D\x26\x31\x43\x47\x38\x14\x14\x2C\x32");
    command(CMD_INVON, 0, NULL);
    command(CMD_SLPOUT, 0, NULL);
    sleep_ms(100);

    // Big-endian column and row ranges: GRAM is 240 wide and 320 tall.
    command(CMD_CASET, 4, "\x00\x00\x00\xef");
    command(CMD_RASET, 4, "\x00\x00\x01\x3f");
    const char madctl = (char)(MADCTL_ROW_ORDER | MADCTL_SCAN_ORDER);
    command(CMD_MADCTL, 1, &madctl);

    // Clear GRAM to black by clocking out one zero byte repeatedly.
    static const uint8_t zero = 0;
    uint8_t cmd = CMD_RAMWR;
    gpio_put(PIN_DC, 0);
    gpio_put(PIN_CS, 0);
    write_blocking(&cmd, 1);
    gpio_put(PIN_DC, 1);
    configure_dma(false);
    write_blocking(&zero, ZB_PANEL_WIDTH * ZB_PANEL_HEIGHT * 2u);
    configure_dma(true);
    gpio_put(PIN_CS, 1);

    command(CMD_TEON, 1, "\x00");
    command(CMD_STE, 2, "\x00\x00");
    command(CMD_DISPON, 0, NULL);
    zb_display_set_backlight(BACKLIGHT_DEFAULT);
}

zb_display_status_t zb_display_init(void) {
    if (state != STATE_UNINIT) {
        // A MicroPython soft reset stops every PWM slice (machine_pwm_deinit_all
        // in ports/rp2/machine_pwm.c), which freezes the backlight pin high or
        // low. Start the slice again at the boot level: an app may have left
        // the panel dark. The rest of the display survives the reset.
        pwm_set_enabled(pwm_gpio_to_slice_num(PIN_BL), true);
        zb_display_set_backlight(BACKLIGHT_DEFAULT);
        return ZB_DISPLAY_OK;
    }
    // The block's GPIO window must cover GPIO32..39. Setting the base fails
    // if another owner already uses PIO1 with base 0.
    if (pio_set_gpio_base(DISPLAY_PIO, 16) != PICO_OK) {
        return ZB_DISPLAY_NO_RESOURCES;
    }
    int claimed = pio_claim_unused_sm(DISPLAY_PIO, false);
    if (claimed < 0) {
        return ZB_DISPLAY_NO_RESOURCES;
    }
    sm = (uint)claimed;
    if (!pio_can_add_program(DISPLAY_PIO, &st7789_parallel_program)) {
        pio_sm_unclaim(DISPLAY_PIO, sm);
        return ZB_DISPLAY_NO_RESOURCES;
    }
    uint offset = (uint)pio_add_program(DISPLAY_PIO, &st7789_parallel_program);
    dma_channel = dma_claim_unused_channel(false);
    if (dma_channel < 0) {
        pio_remove_program(DISPLAY_PIO, &st7789_parallel_program, offset);
        pio_sm_unclaim(DISPLAY_PIO, sm);
        return ZB_DISPLAY_NO_RESOURCES;
    }

    pio_gpio_init(DISPLAY_PIO, PIN_WR);
    gpio_init(PIN_RD);
    gpio_set_dir(PIN_RD, GPIO_OUT);
    for (uint i = 0; i < 8; i++) {
        pio_gpio_init(DISPLAY_PIO, PIN_D0 + i);
    }
    pio_sm_set_consecutive_pindirs(DISPLAY_PIO, sm, PIN_D0, 8, true);
    pio_sm_set_consecutive_pindirs(DISPLAY_PIO, sm, PIN_WR, 1, true);

    pio_sm_config c = st7789_parallel_program_get_default_config(offset);
    sm_config_set_out_pins(&c, PIN_D0, 8);
    sm_config_set_sideset_pins(&c, PIN_WR);
    sm_config_set_fifo_join(&c, PIO_FIFO_JOIN_TX);
    sm_config_set_out_shift(&c, false, true, 8);
    // Vendor rule: the smallest half-integer divider that keeps the PIO at or
    // below 44 MHz, and never below 1.
    uint32_t sys_hz = clock_get_hz(clk_sys);
    uint32_t div_x2 = (uint32_t)(((uint64_t)sys_hz * 2u + MAX_PIO_CLK_HZ - 1u) / MAX_PIO_CLK_HZ);
    if (div_x2 < 2u) {
        div_x2 = 2u;
    }
    sm_config_set_clkdiv_int_frac8(&c, div_x2 / 2u, (uint8_t)((div_x2 & 1u) ? 128u : 0u));
    pio_sm_init(DISPLAY_PIO, sm, offset, &c);
    pio_sm_set_enabled(DISPLAY_PIO, sm, true);

    configure_dma(true);
    gpio_put(PIN_RD, 1);

    panel_init();

    // Interrupts are shared with other owners: DMA_IRQ_1 for the channel,
    // IO_IRQ_BANK0 for TE through a raw handler that touches only GPIO21, as
    // CYW43 does for GPIO24. MicroPython's machine_pin handler acknowledges
    // every pin's edges, so the TE handler must run ahead of it, as the button
    // handler does (src/input.c).
    dma_irqn_acknowledge_channel(DISPLAY_DMA_IRQ_INDEX, (uint)dma_channel);
    irq_add_shared_handler(DMA_IRQ_1, display_dma_irq, PICO_SHARED_IRQ_HANDLER_DEFAULT_ORDER_PRIORITY);
    dma_irqn_set_channel_enabled(DISPLAY_DMA_IRQ_INDEX, (uint)dma_channel, true);
    irq_set_enabled(DMA_IRQ_1, true);
    gpio_add_raw_irq_handler_with_order_priority_masked(1u << PIN_TE, display_te_irq,
                                                        PICO_SHARED_IRQ_HANDLER_HIGHEST_ORDER_PRIORITY);
    irq_set_enabled(IO_IRQ_BANK0, true);

    resources = (zb_display_resources_t){
        .pio_index = DISPLAY_PIO_INDEX,
        .sm = (uint8_t)sm,
        .program_offset = (uint8_t)offset,
        .gpio_base = (uint8_t)pio_get_gpio_base(DISPLAY_PIO),
        .dma_channel = (int8_t)dma_channel,
        .dma_irq_index = DISPLAY_DMA_IRQ_INDEX,
        .irq_core = (uint8_t)get_core_num(),
        .pwm_slice = (uint8_t)pwm_gpio_to_slice_num(PIN_BL),
        .pio_clkdiv_x256 = div_x2 * 128u,
        .sys_clk_hz = sys_hz,
    };
    state = STATE_IDLE;
    return ZB_DISPLAY_OK;
}

bool zb_display_ready(void) {
    return state == STATE_IDLE;
}

zb_display_state_t zb_display_state(uint32_t *frame_seq) {
    uint32_t save = save_and_disable_interrupts();
    state_t s = state;
    uint32_t seq = frames_started;
    restore_interrupts(save);
    if (frame_seq) {
        *frame_seq = seq;
    }
    switch (s) {
    case STATE_IDLE:
        return ZB_DISPLAY_STATE_IDLE;
    case STATE_WAIT_TE:
        return ZB_DISPLAY_STATE_WAIT_TE;
    case STATE_STREAMING:
        return ZB_DISPLAY_STATE_STREAMING;
    case STATE_UNINIT:
        break;
    }
    return ZB_DISPLAY_STATE_OFF;
}

void zb_display_sample(zb_display_sample_t *out) {
    uint32_t save = save_and_disable_interrupts();
    out->state = zb_display_state(&out->frame_seq);
    out->chunks_done = chunks_done;
    out->dma_busy = dma_channel >= 0 && dma_channel_is_busy((uint)dma_channel);
    restore_interrupts(save);
}

uint16_t *zb_display_framebuffer(void) {
    return framebuffer;
}

zb_display_status_t zb_display_present(zb_present_mode_t mode) {
    uint32_t save = save_and_disable_interrupts();
    if (state == STATE_UNINIT) {
        restore_interrupts(save);
        return ZB_DISPLAY_NOT_INITIALIZED;
    }
    if (state != STATE_IDLE) {
        stats.busy_rejections++;
        restore_interrupts(save);
        return ZB_DISPLAY_BUSY;
    }
    if (mode == ZB_PRESENT_VSYNC) {
        state = STATE_WAIT_TE;
        te_armed_us = time_us_32();
        gpio_acknowledge_irq(PIN_TE, GPIO_IRQ_EDGE_RISE);
        gpio_set_irq_enabled(PIN_TE, GPIO_IRQ_EDGE_RISE, true);
    } else {
        begin_frame();
    }
    restore_interrupts(save);
    return ZB_DISPLAY_OK;
}

void zb_display_poll(void) {
    if (state != STATE_WAIT_TE) {
        return;
    }
    if (time_us_32() - te_armed_us < ZB_DISPLAY_TE_TIMEOUT_US) {
        return;
    }
    uint32_t save = save_and_disable_interrupts();
    if (state == STATE_WAIT_TE) {
        gpio_set_irq_enabled(PIN_TE, GPIO_IRQ_EDGE_RISE, false);
        stats.te_timeouts++;
        begin_frame();
    }
    restore_interrupts(save);
}

void zb_display_wait(void) {
    while (state == STATE_WAIT_TE || state == STATE_STREAMING) {
        zb_display_poll();
        tight_loop_contents();
    }
}

void zb_display_set_backlight(uint8_t brightness) {
    if (brightness == 0) {
        pwm_set_gpio_level(PIN_BL, 0);
        return;
    }
    float level = powf((float)brightness / 255.0f, 2.8f);
    uint16_t value = (uint16_t)(BACKLIGHT_MIN + (uint32_t)(level * (65535.0f - BACKLIGHT_MIN) + 0.5f));
    pwm_set_gpio_level(PIN_BL, value);
}

void zb_display_get_resources(zb_display_resources_t *out) {
    *out = resources;
}

void zb_display_get_stats(zb_display_stats_t *out) {
    uint32_t save = save_and_disable_interrupts();
    *out = stats;
    restore_interrupts(save);
}

void zb_display_reset_stats(void) {
    uint32_t save = save_and_disable_interrupts();
    stats = (zb_display_stats_t){0};
    restore_interrupts(save);
}
