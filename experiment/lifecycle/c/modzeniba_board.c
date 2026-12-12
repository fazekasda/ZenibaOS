// SPDX-License-Identifier: Apache-2.0
//
// `_zeniba_board`: MicroPython binding of the P02 board services for the
// P08 lifecycle image. It replaces the vendor `st7789` module and exposes
// the display (160 x 120 RGB565, pixel doubled), the six buttons, the
// PCF85063A clock, a memory snapshot, and (SET04) USB presence, battery
// voltage, the raw ambient light reading and the four rear lights.
//
// Every board service belongs to the core that initialised it. init() runs
// on core 0 from system code, so every call here refuses any other core:
// the foreground (core 0) may draw, the worker (core 1) may not. The
// framebuffer is static SRAM and is never handed to Python, so nothing in
// the GC heap aliases memory the display interrupt reads.
//
// Drawing helpers wait until the previous frame has left the DMA engine
// before they touch the framebuffer. The wait is bounded: a frame takes
// about 8 ms plus at most the 50 ms TE timeout, so after 200 ms the helper
// raises OSError(ETIMEDOUT) instead of holding core 0.

#include <malloc.h>
#include <string.h>

#include "py/mperrno.h"
#include "py/obj.h"
#include "py/runtime.h"

#include "hardware/sync.h"
#include "hardware/timer.h"
#include "pico/platform.h"

#include "zb_buttons.h"
#include "zb_clockface.h"
#include "zb_diag.h"
#include "zb_display.h"
#include "zb_input.h"
#include "zb_power.h"
#include "zb_rtc.h"

// Hardware stays initialised across a soft reset: the interrupt handlers,
// the PIO program and the DMA channel are claimed once per power-on. Two
// things do not: MicroPython disables every pin's edge interrupts and stops
// every PWM slice, so each init() enables the button edges and starts the
// backlight again. A soft reset also stops the rear lights' PWM slices,
// which freezes each light at its last output, so each init() turns the
// lights off if anything left them on PWM.
static bool board_ready;
static zb_rtc_status_t rtc_init_status = ZB_RTC_NOT_INITIALIZED;
static zb_display_status_t display_init_status = ZB_DISPLAY_NOT_INITIALIZED;
// Largest malloc arena seen by stats() or mem() since power-on. The arena is
// what malloc has taken from the SRAM heap region; it is a footprint, not live
// usage, and like every static here it survives a soft reset.
static uint32_t malloc_arena_peak;
// init() calls since power-on: 1 on the first run after a cold boot, one more
// per soft reset. Tells a log which values carry over from earlier runs.
static uint32_t init_calls;
// What the last init() did with the always-on timer, as clock_sync() reports.
static zb_clock_sync_t clock_sync_result = ZB_CLOCK_UNSET;

static void require_core0(void) {
    if (get_core_num() != 0) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("board services: core 0 only"));
    }
}

static void require_ready(void) {
    require_core0();
    if (!board_ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("board services: call init() first"));
    }
}

// init() -> (rtc_status, display_status). RTC first (it raises POWER_EN,
// which also powers the panel), then the display, then the buttons, as
// docs/board-services.md requires. Call it before the radio starts so the
// display gets PIO1 with GPIO base 16. Later calls return the first result,
// enable the button edge interrupts again and put the backlight back to its
// boot level, both of which a soft reset takes away.
// Every call also copies a valid PCF85063A time into the always-on timer
// when the timer reads a year before 2025, and clock_sync() reports what
// the last call did with it.
static mp_obj_t zb_py_init(void) {
    require_core0();
    ++init_calls;
    if (!board_ready) {
        rtc_init_status = zb_rtc_init();
        display_init_status = zb_display_init();
        board_ready = true;
    } else if (display_init_status == ZB_DISPLAY_OK) {
        zb_display_init();
    }
    zb_input_init();
    zb_lights_reset();
    // The always-on timer survives a soft reset, so later calls find it kept.
    clock_sync_result = zb_rtc_sync_clock();
    mp_obj_t items[2] = {
        MP_OBJ_NEW_SMALL_INT(rtc_init_status),
        MP_OBJ_NEW_SMALL_INT(display_init_status),
    };
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zb_py_init_obj, zb_py_init);

#define DRAW_WAIT_US 200000u

static void draw_wait(void) {
    uint32_t t0 = time_us_32();
    for (;;) {
        zb_display_state_t st = zb_display_state(NULL);
        if (st != ZB_DISPLAY_STATE_WAIT_TE && st != ZB_DISPLAY_STATE_STREAMING) {
            return;
        }
        if (time_us_32() - t0 > DRAW_WAIT_US) {
            mp_raise_OSError(MP_ETIMEDOUT);
        }
        zb_display_poll();
    }
}

static int arg_int(mp_obj_t o, int lo, int hi) {
    mp_int_t v = mp_obj_get_int(o);
    if (v < lo || v > hi) {
        mp_raise_ValueError(MP_ERROR_TEXT("out of range"));
    }
    return (int)v;
}

// fill(x, y, w, h, color). Clipped to the framebuffer.
static mp_obj_t zb_py_fill(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    require_ready();
    int x = arg_int(args[0], -32768, 32767), y = arg_int(args[1], -32768, 32767);
    int w = arg_int(args[2], 0, 32767), h = arg_int(args[3], 0, 32767);
    uint16_t color = (uint16_t)arg_int(args[4], 0, 0xffff);
    draw_wait();
    zb_fill_rect(zb_display_framebuffer(), x, y, w, h, color);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zb_py_fill_obj, 5, 5, zb_py_fill);

// text(x, y, string, scale, color) -> width in pixels. 5 x 7 glyphs.
static mp_obj_t zb_py_text(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    require_ready();
    int x = arg_int(args[0], -32768, 32767), y = arg_int(args[1], -32768, 32767);
    const char *s = mp_obj_str_get_str(args[2]);
    int scale = arg_int(args[3], 1, 8);
    uint16_t color = (uint16_t)arg_int(args[4], 0, 0xffff);
    draw_wait();
    return MP_OBJ_NEW_SMALL_INT(zb_draw_text(zb_display_framebuffer(), x, y, s, scale, color));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zb_py_text_obj, 5, 5, zb_py_text);

// present(vsync=False) -> status. Returns at once; ZB_DISPLAY_BUSY (1) while
// the previous frame is still pending or on the wire.
static mp_obj_t zb_py_present(size_t n_args, const mp_obj_t *args) {
    require_ready();
    bool vsync = n_args > 0 && mp_obj_is_true(args[0]);
    return MP_OBJ_NEW_SMALL_INT(zb_display_present(vsync ? ZB_PRESENT_VSYNC : ZB_PRESENT_NOW));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zb_py_present_obj, 0, 1, zb_py_present);

static mp_obj_t zb_py_ready(void) {
    require_ready();
    return mp_obj_new_bool(zb_display_ready());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zb_py_ready_obj, zb_py_ready);

static mp_obj_t zb_py_backlight(mp_obj_t level) {
    require_ready();
    zb_display_set_backlight((uint8_t)arg_int(level, 0, 255));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zb_py_backlight_obj, zb_py_backlight);

// poll() -> None, or (pressed, released, held, first_edge_us, now_us, lost,
// queued). Runs the display's TE fallback too. System code calls it between
// dispatcher runs. first_edge_us is the observation time of the earliest
// press reported, so now_us - first_edge_us is the press-to-poll latency.
static mp_obj_t zb_py_poll(void) {
    require_ready();
    zb_display_poll();
    zb_input_event_t ev = zb_input_poll();
    const zb_buttons_t *b = &ev.buttons;
    if (!b->pressed && !b->released && !b->lost) {
        return mp_const_none;
    }
    mp_obj_t items[7] = {
        MP_OBJ_NEW_SMALL_INT(b->pressed),
        MP_OBJ_NEW_SMALL_INT(b->released),
        MP_OBJ_NEW_SMALL_INT(b->held),
        mp_obj_new_int_from_uint(ev.first_edge_us),
        mp_obj_new_int_from_uint(ev.now_us),
        MP_OBJ_NEW_SMALL_INT(b->lost),
        MP_OBJ_NEW_SMALL_INT(b->queued),
    };
    return mp_obj_new_tuple(7, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zb_py_poll_obj, zb_py_poll);

static mp_obj_t time_tuple(const zb_time_t *t) {
    mp_obj_t items[7] = {
        MP_OBJ_NEW_SMALL_INT(t->year), MP_OBJ_NEW_SMALL_INT(t->month),
        MP_OBJ_NEW_SMALL_INT(t->day), MP_OBJ_NEW_SMALL_INT(t->hour),
        MP_OBJ_NEW_SMALL_INT(t->minute), MP_OBJ_NEW_SMALL_INT(t->second),
        MP_OBJ_NEW_SMALL_INT(t->weekday),
    };
    return mp_obj_new_tuple(7, items);
}

// rtc() -> (status, (year, month, day, hour, minute, second, weekday)).
// Status 0 ok, 1 unset (oscillator stopped: do not trust), 2 invalid,
// 3 I/O error, 4 not initialised.
static mp_obj_t zb_py_rtc(void) {
    require_ready();
    zb_time_t t = {0};
    zb_rtc_status_t st = zb_rtc_read(&t);
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(st), time_tuple(&t)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zb_py_rtc_obj, zb_py_rtc);

// rtc_set("YYYY-MM-DD HH:MM:SS") -> status. Writes and verifies the
// PCF85063A, then sets the always-on timer to the same UTC time. Status as
// before: 0 ok, otherwise an error status.
static mp_obj_t zb_py_rtc_set(mp_obj_t text) {
    require_ready();
    zb_time_t t;
    if (!zb_time_parse(mp_obj_str_get_str(text), &t)) {
        mp_raise_ValueError(MP_ERROR_TEXT("expected YYYY-MM-DD HH:MM:SS"));
    }
    return MP_OBJ_NEW_SMALL_INT(zb_rtc_set(&t));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zb_py_rtc_set_obj, zb_py_rtc_set);

// clock_sync() -> 'kept', 'copied-from-pcf85063a' or 'unset': what the last
// init() did with the always-on timer (time.time() and TLS read it), by P08's
// sync_clock() rule.
static mp_obj_t zb_py_clock_sync(void) {
    require_ready();
    const char *name = zb_clock_sync_name(clock_sync_result);
    return mp_obj_new_str(name, strlen(name));
}
static MP_DEFINE_CONST_FUN_OBJ_0(zb_py_clock_sync_obj, zb_py_clock_sync);

// usb() -> bool: VBUS_DETECT (GPIO12), True while USB supplies power. It
// says nothing about a data connection or about charging.
static mp_obj_t zb_py_usb(void) {
    require_ready();
    return mp_obj_new_bool(zb_power_usb());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zb_py_usb_obj, zb_py_usb);

static void sense_check(zb_sense_status_t st) {
    if (st == ZB_SENSE_BUSY) {
        mp_raise_OSError(MP_EBUSY);
    }
    if (st != ZB_SENSE_OK) {
        mp_raise_OSError(MP_EIO);
    }
}

// light() -> 0..65535: LIGHT_SENSE (GPIO43, ADC 3), the mean of 8
// conversions in the scale of machine.ADC.read_u16() and the vendor
// badge.light_level(). Raw and uncalibrated. OSError(EBUSY) while the ADC
// is free running or another core changed its channel mid-reading.
static mp_obj_t zb_py_light(void) {
    require_ready();
    uint16_t v = 0;
    sense_check(zb_power_light(&v));
    return MP_OBJ_NEW_SMALL_INT(v);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zb_py_light_obj, zb_py_light);

// battery() -> (millivolts, percent): the vendor formula, 2 x 1.1 V x
// VBAT_SENSE / SENSE_1V1, and the vendor's logistic curve to 0..100. The
// percentage is an approximation and reads high while USB charges the
// cell. OSError(EBUSY) as light(); OSError(EIO) on an ADC error or a
// SENSE_1V1 reading outside its plausible window.
static mp_obj_t zb_py_battery(void) {
    require_ready();
    zb_battery_t b;
    sense_check(zb_power_battery(&b));
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(b.millivolts), MP_OBJ_NEW_SMALL_INT(b.percent)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zb_py_battery_obj, zb_py_battery);

// lights() -> (cl0, cl1, cl2, cl3); lights(level) sets all four;
// lights(cl0, cl1, cl2, cl3) sets each. Brightness 0..255, all 0 at boot
// and after every init(). Returns the levels now in effect.
static mp_obj_t zb_py_lights(size_t n_args, const mp_obj_t *args) {
    require_ready();
    if (n_args != 0 && n_args != 1 && n_args != ZB_LIGHTS) {
        mp_raise_TypeError(MP_ERROR_TEXT("lights() takes 0, 1 or 4 levels"));
    }
    uint8_t lv[ZB_LIGHTS];
    if (n_args) {
        for (size_t i = 0; i < ZB_LIGHTS; i++) {
            lv[i] = (uint8_t)arg_int(args[n_args == 1 ? 0 : i], 0, 255);
        }
        zb_lights_set(lv);
    }
    zb_lights_get(lv);
    mp_obj_t items[ZB_LIGHTS];
    for (size_t i = 0; i < ZB_LIGHTS; i++) {
        items[i] = MP_OBJ_NEW_SMALL_INT(lv[i]);
    }
    return mp_obj_new_tuple(ZB_LIGHTS, items);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zb_py_lights_obj, 0, ZB_LIGHTS, zb_py_lights);

static void put(mp_obj_t dict, qstr key, uint32_t value) {
    mp_obj_dict_store(dict, MP_OBJ_NEW_QSTR(key), mp_obj_new_int_from_uint(value));
}

// stats() -> dict. Display, input and RTC counters, and the SRAM side of
// memory: static data, the malloc arena now and at its peak, and PSRAM size.
// The GC heap (PSRAM) and both stack peaks come from _zeniba.stats().
static mp_obj_t zb_py_stats(void) {
    require_ready();
    zb_diag_snapshot_t s;
    zb_diag_collect(&s);
    zb_display_stats_t d;
    zb_display_get_stats(&d);
    zb_input_stats_t in;
    zb_input_get_stats(&in);
    zb_rtc_stats_t r;
    zb_rtc_get_stats(&r);
    struct mallinfo mi = mallinfo();
    if ((uint32_t)mi.arena > malloc_arena_peak) {
        malloc_arena_peak = (uint32_t)mi.arena;
    }
    mp_obj_t dict = mp_obj_new_dict(0);
    put(dict, MP_QSTR_sys_hz, s.sys_clk_hz);
    put(dict, MP_QSTR_vreg_mv, s.vreg_mv);
    put(dict, MP_QSTR_sram_static, (uint32_t)(s.bss_end - s.data_start));
    put(dict, MP_QSTR_sram_malloc_used, s.heap_used);
    put(dict, MP_QSTR_sram_malloc_peak, malloc_arena_peak);
    put(dict, MP_QSTR_sram_heap_limit, (uint32_t)(s.heap_limit - s.bss_end));
    put(dict, MP_QSTR_psram_size, s.psram_size);
    put(dict, MP_QSTR_inits, init_calls);
    put(dict, MP_QSTR_dma_claimed, s.dma_claimed);
    put(dict, MP_QSTR_pio1_sm, s.pio_sm_claimed[1]);
    put(dict, MP_QSTR_pio1_base, s.pio_gpio_base[1]);
    put(dict, MP_QSTR_frames, d.frames);
    put(dict, MP_QSTR_frame_us_max, d.max_frame_us);
    put(dict, MP_QSTR_frame_us_min, d.min_frame_us);
    put(dict, MP_QSTR_refill_us_max, d.max_refill_us);
    put(dict, MP_QSTR_te_timeouts, d.te_timeouts);
    put(dict, MP_QSTR_busy, d.busy_rejections);
    put(dict, MP_QSTR_presses, in.presses);
    put(dict, MP_QSTR_lost_taps, in.lost_taps);
    put(dict, MP_QSTR_resyncs, in.resyncs);
    put(dict, MP_QSTR_latency_us_max, in.max_latency_us);
    put(dict, MP_QSTR_poll_gap_us_max, in.max_poll_gap_us);
    put(dict, MP_QSTR_rtc_reads, r.reads);
    put(dict, MP_QSTR_rtc_errors, r.errors);
    put(dict, MP_QSTR_rtc_read_us_max, r.max_read_us);
    return dict;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zb_py_stats_obj, zb_py_stats);

// mem() -> (malloc_live, malloc_arena): bytes malloc has handed out now, and
// the arena it holds. One mallinfo() and a 2-tuple, cheap enough for the
// system loop to sample. Also feeds the arena maximum of stats().
static mp_obj_t zb_py_mem(void) {
    require_core0();
    struct mallinfo mi = mallinfo();
    if ((uint32_t)mi.arena > malloc_arena_peak) {
        malloc_arena_peak = (uint32_t)mi.arena;
    }
    mp_obj_t items[2] = {
        mp_obj_new_int_from_uint((uint32_t)mi.uordblks),
        mp_obj_new_int_from_uint((uint32_t)mi.arena),
    };
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zb_py_mem_obj, zb_py_mem);

static mp_obj_t zb_py_rgb(mp_obj_t r, mp_obj_t g, mp_obj_t b) {
    return MP_OBJ_NEW_SMALL_INT(zb_rgb565((uint8_t)arg_int(r, 0, 255), (uint8_t)arg_int(g, 0, 255),
        (uint8_t)arg_int(b, 0, 255)));
}
static MP_DEFINE_CONST_FUN_OBJ_3(zb_py_rgb_obj, zb_py_rgb);

static const mp_rom_map_elem_t zb_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zeniba_board) },
    { MP_ROM_QSTR(MP_QSTR_init), MP_ROM_PTR(&zb_py_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_fill), MP_ROM_PTR(&zb_py_fill_obj) },
    { MP_ROM_QSTR(MP_QSTR_text), MP_ROM_PTR(&zb_py_text_obj) },
    { MP_ROM_QSTR(MP_QSTR_present), MP_ROM_PTR(&zb_py_present_obj) },
    { MP_ROM_QSTR(MP_QSTR_ready), MP_ROM_PTR(&zb_py_ready_obj) },
    { MP_ROM_QSTR(MP_QSTR_backlight), MP_ROM_PTR(&zb_py_backlight_obj) },
    { MP_ROM_QSTR(MP_QSTR_poll), MP_ROM_PTR(&zb_py_poll_obj) },
    { MP_ROM_QSTR(MP_QSTR_rtc), MP_ROM_PTR(&zb_py_rtc_obj) },
    { MP_ROM_QSTR(MP_QSTR_rtc_set), MP_ROM_PTR(&zb_py_rtc_set_obj) },
    { MP_ROM_QSTR(MP_QSTR_clock_sync), MP_ROM_PTR(&zb_py_clock_sync_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&zb_py_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_mem), MP_ROM_PTR(&zb_py_mem_obj) },
    { MP_ROM_QSTR(MP_QSTR_usb), MP_ROM_PTR(&zb_py_usb_obj) },
    { MP_ROM_QSTR(MP_QSTR_light), MP_ROM_PTR(&zb_py_light_obj) },
    { MP_ROM_QSTR(MP_QSTR_battery), MP_ROM_PTR(&zb_py_battery_obj) },
    { MP_ROM_QSTR(MP_QSTR_lights), MP_ROM_PTR(&zb_py_lights_obj) },
    { MP_ROM_QSTR(MP_QSTR_rgb), MP_ROM_PTR(&zb_py_rgb_obj) },
    { MP_ROM_QSTR(MP_QSTR_WIDTH), MP_ROM_INT(ZB_LORES_WIDTH) },
    { MP_ROM_QSTR(MP_QSTR_HEIGHT), MP_ROM_INT(ZB_LORES_HEIGHT) },
    { MP_ROM_QSTR(MP_QSTR_HOME), MP_ROM_INT(ZB_BUTTON_HOME) },
    { MP_ROM_QSTR(MP_QSTR_A), MP_ROM_INT(ZB_BUTTON_A) },
    { MP_ROM_QSTR(MP_QSTR_B), MP_ROM_INT(ZB_BUTTON_B) },
    { MP_ROM_QSTR(MP_QSTR_C), MP_ROM_INT(ZB_BUTTON_C) },
    { MP_ROM_QSTR(MP_QSTR_UP), MP_ROM_INT(ZB_BUTTON_UP) },
    { MP_ROM_QSTR(MP_QSTR_DOWN), MP_ROM_INT(ZB_BUTTON_DOWN) },
};
static MP_DEFINE_CONST_DICT(zb_module_globals, zb_module_globals_table);

const mp_obj_module_t zeniba_board_user_cmodule = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zb_module_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zeniba_board, zeniba_board_user_cmodule);
