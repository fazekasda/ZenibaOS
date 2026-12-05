// SPDX-License-Identifier: Apache-2.0
//
// Board diagnostics: clocks, SRAM and PSRAM layout, PSRAM pattern test,
// peripheral claims and interrupt state, plus the statistics of the display,
// input and RTC services. Output is one "key=value" line per topic so bench
// logs can be compared with grep.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "zb_stack.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint32_t sys_clk_hz;
    uint32_t peri_clk_hz;
    uint32_t vreg_mv;
    uint32_t chip_revision;     // rp2350_chip_version(): 1 = A0/A1, 2 = A2, ...
    uint8_t core;
    // SRAM 0x20000000..0x20082000
    uintptr_t data_start;
    uintptr_t bss_end;          // end of static data
    uintptr_t heap_limit;
    uint32_t heap_used;         // malloc arena, from mallinfo
    uintptr_t stack_bottom;     // core 0 stack, from the linker script
    uintptr_t stack_top;
    // Deepest core 0 stack use since zb_diag_paint_stack. Trust stack_peak
    // only when stack_status is ZB_STACK_OK: UNPAINTED means no measurement,
    // EXHAUSTED means the guard words at the bottom were overwritten.
    zb_stack_status_t stack_status;
    uint32_t stack_peak;        // bytes
    // PSRAM
    bool psram_available;
    uint32_t psram_size;
    uint32_t qmi_m1_timing;
    uint32_t qmi_m0_timing;
    // Claims observed at the time of the snapshot
    uint32_t dma_claimed;       // bit n = channel n
    uint8_t pio_sm_claimed[3];  // bit n = state machine n of PIO0..2
    uint8_t pio_gpio_base[3];
    bool irq_dma0, irq_dma1, irq_bank0;  // enabled on this core
} zb_diag_snapshot_t;

typedef struct {
    uint32_t offset;
    uint32_t length;
    uint32_t write_us;
    uint32_t read_us;
    uint32_t errors;
    uint32_t first_error_offset;
} zb_psram_test_t;

// Fills the unused part of the core 0 stack with a pattern. Call early from
// main on core 0. zb_diag_collect then reports the deepest use since.
void zb_diag_paint_stack(void);
void zb_diag_collect(zb_diag_snapshot_t *out);

// Destructive: writes and verifies [offset, offset + length) of PSRAM through
// the uncached alias. Only call on a region nothing else uses. Returns false if
// PSRAM is absent or the range is out of bounds.
bool zb_diag_psram_test(uint32_t offset, uint32_t length, uint32_t seed, zb_psram_test_t *out);

// Prints every topic with printf.
void zb_diag_print(const zb_diag_snapshot_t *snap);
void zb_diag_print_psram(const zb_psram_test_t *t);

#ifdef __cplusplus
}
#endif
