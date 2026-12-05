// SPDX-License-Identifier: Apache-2.0
#include "zb_stack.h"

zb_stack_watermark_t zb_stack_scan(const volatile uint32_t *bottom, const volatile uint32_t *top,
                                   bool painted) {
    zb_stack_watermark_t w = {ZB_STACK_UNPAINTED, 0u, 0u};
    if (top <= bottom) {
        return w;
    }
    size_t words = (size_t)(top - bottom);
    w.size = (uint32_t)(words * sizeof(uint32_t));
    if (!painted || words < ZB_STACK_GUARD_WORDS) {
        return w;
    }
    for (size_t i = 0; i < ZB_STACK_GUARD_WORDS; i++) {
        if (bottom[i] != ZB_STACK_PATTERN) {
            w.status = ZB_STACK_EXHAUSTED;
            w.peak = w.size;
            return w;
        }
    }
    size_t i = ZB_STACK_GUARD_WORDS;
    while (i < words && bottom[i] == ZB_STACK_PATTERN) {
        i++;
    }
    w.status = ZB_STACK_OK;
    w.peak = (uint32_t)((words - i) * sizeof(uint32_t));
    return w;
}

const char *zb_stack_status_name(zb_stack_status_t status) {
    switch (status) {
    case ZB_STACK_UNPAINTED:
        return "unpainted";
    case ZB_STACK_OK:
        return "ok";
    case ZB_STACK_EXHAUSTED:
        return "exhausted";
    }
    return "?";
}
