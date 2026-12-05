// SPDX-License-Identifier: Apache-2.0
#include "zb_diag.h"

#include <malloc.h>
#include <stdio.h>

#include "hardware/clocks.h"
#include "hardware/dma.h"
#include "hardware/irq.h"
#include "hardware/pio.h"
#include "hardware/psram.h"
#include "hardware/structs/qmi.h"
#include "hardware/sync.h"
#include "hardware/timer.h"
#include "hardware/vreg.h"
#include "pico/platform.h"
#include "zb_display.h"
#include "zb_input.h"
#include "zb_rtc.h"
#include "zb_stack.h"

// Linker script symbols. Arrays of unknown size, so the compiler does not
// assume a one-byte object when the code walks the stack range.
extern uint32_t __data_start__[], __bss_end__[], __HeapLimit[], __StackBottom[], __StackTop[];

#define PSRAM_UNCACHED_BASE 0x15000000u

static bool stack_painted;

void zb_diag_paint_stack(void) {
    uint32_t marker;
    uintptr_t limit = ((uintptr_t)&marker - 256u) & ~(uintptr_t)3u;
    for (uintptr_t p = (uintptr_t)__StackBottom; p < limit; p += 4) {
        *(volatile uint32_t *)p = ZB_STACK_PATTERN;
    }
    stack_painted = true;
}

static uint32_t vreg_millivolts(enum vreg_voltage v) {
    // RP2350: 0.55 V to 1.30 V in 50 mV steps for codes 0..15.
    unsigned code = (unsigned)v;
    return code <= 15u ? 550u + 50u * code : 0u;
}

void zb_diag_collect(zb_diag_snapshot_t *s) {
    *s = (zb_diag_snapshot_t){0};
    s->sys_clk_hz = clock_get_hz(clk_sys);
    s->peri_clk_hz = clock_get_hz(clk_peri);
    s->vreg_mv = vreg_millivolts(vreg_get_voltage());
    s->chip_revision = rp2350_chip_version();
    s->core = (uint8_t)get_core_num();

    s->data_start = (uintptr_t)__data_start__;
    s->bss_end = (uintptr_t)__bss_end__;
    s->heap_limit = (uintptr_t)__HeapLimit;
    struct mallinfo mi = mallinfo();
    s->heap_used = (uint32_t)mi.uordblks;
    s->stack_bottom = (uintptr_t)__StackBottom;
    s->stack_top = (uintptr_t)__StackTop;
    zb_stack_watermark_t w = zb_stack_scan((const volatile uint32_t *)__StackBottom,
                                           (const volatile uint32_t *)__StackTop, stack_painted);
    s->stack_status = w.status;
    s->stack_peak = w.peak;

    s->psram_available = psram_is_available();
    s->psram_size = s->psram_available ? (uint32_t)psram_get_size() : 0u;
    s->qmi_m0_timing = qmi_hw->m[0].timing;
    s->qmi_m1_timing = qmi_hw->m[1].timing;

    for (uint ch = 0; ch < NUM_DMA_CHANNELS; ch++) {
        if (dma_channel_is_claimed(ch)) {
            s->dma_claimed |= 1u << ch;
        }
    }
    for (uint i = 0; i < NUM_PIOS; i++) {
        PIO pio = pio_get_instance(i);
        for (uint smi = 0; smi < NUM_PIO_STATE_MACHINES; smi++) {
            if (pio_sm_is_claimed(pio, smi)) {
                s->pio_sm_claimed[i] |= (uint8_t)(1u << smi);
            }
        }
        s->pio_gpio_base[i] = (uint8_t)pio_get_gpio_base(pio);
    }
    s->irq_dma0 = irq_is_enabled(DMA_IRQ_0);
    s->irq_dma1 = irq_is_enabled(DMA_IRQ_1);
    s->irq_bank0 = irq_is_enabled(IO_IRQ_BANK0);
}

bool zb_diag_psram_test(uint32_t offset, uint32_t length, uint32_t seed, zb_psram_test_t *out) {
    *out = (zb_psram_test_t){.offset = offset, .length = length};
    if (!psram_is_available()) {
        return false;
    }
    uint32_t size = (uint32_t)psram_get_size();
    if ((offset | length) & 3u || offset > size || length > size - offset) {
        return false;
    }
    volatile uint32_t *base = (volatile uint32_t *)(PSRAM_UNCACHED_BASE + offset);
    uint32_t words = length / 4u;

    // Address-dependent pattern: catches stuck, aliased and swapped address lines.
    uint32_t t0 = time_us_32();
    for (uint32_t i = 0; i < words; i++) {
        base[i] = (i * 0x9e3779b9u) ^ seed;
    }
    out->write_us = time_us_32() - t0;

    t0 = time_us_32();
    for (uint32_t i = 0; i < words; i++) {
        if (base[i] != ((i * 0x9e3779b9u) ^ seed)) {
            if (out->errors == 0) {
                out->first_error_offset = offset + i * 4u;
            }
            out->errors++;
        }
    }
    out->read_us = time_us_32() - t0;
    return true;
}

static uint32_t kib_per_s(uint32_t bytes, uint32_t us) {
    return us ? (uint32_t)(((uint64_t)bytes * 1000000u / 1024u) / us) : 0u;
}

void zb_diag_print_psram(const zb_psram_test_t *t) {
    printf("[psram-test] offset=0x%06lx length=%lu errors=%lu first_error=0x%06lx write_us=%lu "
           "read_us=%lu write_kib_s=%lu read_kib_s=%lu\n",
           (unsigned long)t->offset, (unsigned long)t->length, (unsigned long)t->errors,
           (unsigned long)t->first_error_offset, (unsigned long)t->write_us,
           (unsigned long)t->read_us, (unsigned long)kib_per_s(t->length, t->write_us),
           (unsigned long)kib_per_s(t->length, t->read_us));
}

void zb_diag_print(const zb_diag_snapshot_t *s) {
    printf("[clock] sys_hz=%lu peri_hz=%lu vreg_mv=%lu chip_rev=%lu core=%u now_us=%llu\n",
           (unsigned long)s->sys_clk_hz, (unsigned long)s->peri_clk_hz, (unsigned long)s->vreg_mv,
           (unsigned long)s->chip_revision, s->core, (unsigned long long)time_us_64());
    printf("[sram] data_start=0x%08lx bss_end=0x%08lx static_bytes=%lu heap_limit=0x%08lx "
           "heap_used=%lu stack=0x%08lx-0x%08lx stack_status=%s stack_peak=%lu\n",
           (unsigned long)s->data_start, (unsigned long)s->bss_end,
           (unsigned long)(s->bss_end - SRAM_BASE), (unsigned long)s->heap_limit,
           (unsigned long)s->heap_used, (unsigned long)s->stack_bottom,
           (unsigned long)s->stack_top, zb_stack_status_name(s->stack_status),
           (unsigned long)s->stack_peak);
    printf("[psram] available=%d size=%lu qmi_m0_timing=0x%08lx qmi_m1_timing=0x%08lx\n",
           s->psram_available, (unsigned long)s->psram_size, (unsigned long)s->qmi_m0_timing,
           (unsigned long)s->qmi_m1_timing);
    printf("[claims] dma=0x%04lx pio0_sm=0x%x pio1_sm=0x%x pio2_sm=0x%x pio_gpio_base=%u,%u,%u "
           "irq_dma0=%d irq_dma1=%d irq_bank0=%d\n",
           (unsigned long)s->dma_claimed, s->pio_sm_claimed[0], s->pio_sm_claimed[1],
           s->pio_sm_claimed[2], s->pio_gpio_base[0], s->pio_gpio_base[1], s->pio_gpio_base[2],
           s->irq_dma0, s->irq_dma1, s->irq_bank0);

    zb_display_resources_t r;
    zb_display_get_resources(&r);
    printf("[display-hw] pio=%u sm=%u offset=%u gpio_base=%u clkdiv_x256=%lu dma=%d dma_irq=%u "
           "irq_core=%u te_gpio=21 te_irq=IO_IRQ_BANK0 backlight_pwm_slice=%u sys_hz_at_init=%lu\n",
           r.pio_index, r.sm, r.program_offset, r.gpio_base, (unsigned long)r.pio_clkdiv_x256,
           r.dma_channel, r.dma_irq_index, r.irq_core, r.pwm_slice, (unsigned long)r.sys_clk_hz);

    zb_display_stats_t d;
    zb_display_get_stats(&d);
    uint32_t avg_frame = d.frames ? (uint32_t)(d.total_frame_us / d.frames) : 0u;
    uint32_t avg_refill = d.frames ? (uint32_t)(d.total_refill_us / d.frames) : 0u;
    printf("[display] frames=%lu frame_us_last=%lu frame_us_min=%lu frame_us_max=%lu "
           "frame_us_avg=%lu irq_refill_us_max=%lu irq_refill_us_per_frame=%lu te_waits=%lu "
           "te_wait_us_max=%lu te_timeouts=%lu busy_rejections=%lu\n",
           (unsigned long)d.frames, (unsigned long)d.last_frame_us, (unsigned long)d.min_frame_us,
           (unsigned long)d.max_frame_us, (unsigned long)avg_frame, (unsigned long)d.max_refill_us,
           (unsigned long)avg_refill, (unsigned long)d.te_waits, (unsigned long)d.max_te_wait_us,
           (unsigned long)d.te_timeouts, (unsigned long)d.busy_rejections);

    zb_input_stats_t in;
    zb_input_get_stats(&in);
    printf("[input] gpio_mask=0x%08lx irq=IO_IRQ_BANK0 presses=%lu edges=%lu coalesced=%lu late=%lu "
           "resyncs=%lu lost_taps=%lu latency_us_last=%lu latency_us_max=%lu polls=%lu "
           "poll_gap_us_max=%lu raw=0x%02x\n",
           (unsigned long)in.gpio_mask, (unsigned long)in.presses, (unsigned long)in.edges,
           (unsigned long)in.coalesced, (unsigned long)in.late, (unsigned long)in.resyncs,
           (unsigned long)in.lost_taps,
           (unsigned long)in.last_latency_us, (unsigned long)in.max_latency_us,
           (unsigned long)in.polls, (unsigned long)in.max_poll_gap_us, zb_input_raw());

    zb_rtc_stats_t rt;
    zb_rtc_get_stats(&rt);
    printf("[rtc] bus=i2c0 sda=4 scl=5 addr=0x51 baud_hz=%lu reads=%lu errors=%lu read_us_last=%lu "
           "read_us_max=%lu sets=%lu set_errors=%lu\n",
           (unsigned long)rt.i2c_baud_hz, (unsigned long)rt.reads, (unsigned long)rt.errors,
           (unsigned long)rt.last_read_us, (unsigned long)rt.max_read_us, (unsigned long)rt.sets,
           (unsigned long)rt.set_errors);
}
