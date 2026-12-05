// SPDX-License-Identifier: Apache-2.0
//
// Device-independent stack watermark. zb_diag_paint_stack fills the unused
// part of a stack with ZB_STACK_PATTERN. zb_stack_scan later finds the
// deepest word that no longer holds the pattern. Host tests exercise this
// file directly.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define ZB_STACK_PATTERN 0x5a7ac0deu
// The lowest words of the stack act as a guard. If any of them lost the
// pattern, the stack reached its limit and may have overflowed past it, so
// the peak is no longer a measurement.
#define ZB_STACK_GUARD_WORDS 8u

typedef enum {
    ZB_STACK_UNPAINTED = 0,  // zb_diag_paint_stack has not run: no measurement
    ZB_STACK_OK = 1,         // peak is valid
    ZB_STACK_EXHAUSTED = 2,  // the guard words were overwritten: peak is a lower bound
} zb_stack_status_t;

typedef struct {
    zb_stack_status_t status;
    // Bytes from the top of the stack down to the deepest overwritten word.
    // Valid only with ZB_STACK_OK. With ZB_STACK_EXHAUSTED it is the whole
    // stack size, and with ZB_STACK_UNPAINTED it is 0.
    uint32_t peak;
    uint32_t size;
} zb_stack_watermark_t;

// Scans [bottom, top), which grows downward from top. painted says whether the
// pattern was written. The range must be at least ZB_STACK_GUARD_WORDS long.
zb_stack_watermark_t zb_stack_scan(const volatile uint32_t *bottom, const volatile uint32_t *top,
                                   bool painted);
const char *zb_stack_status_name(zb_stack_status_t status);

#ifdef __cplusplus
}
#endif
