// SPDX-License-Identifier: Apache-2.0
#include "zb_buttons.h"

#include <stdbool.h>

void zb_debounce_init(zb_debounce_t *d, uint8_t raw, uint32_t now_us) {
    raw &= ZB_BUTTON_ALL;
    // Buttons already down at start count as held, without a press event.
    d->stable = raw;
    d->raw = raw;
    d->pending = 0;
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        d->since[i] = now_us;
    }
}

zb_buttons_t zb_debounce_step(zb_debounce_t *d, uint8_t raw, uint8_t edges, uint32_t now_us,
                              uint32_t settle_us) {
    zb_buttons_t out = {0, 0, 0};
    raw &= ZB_BUTTON_ALL;
    d->pending |= (uint8_t)(edges & ZB_BUTTON_ALL & ~d->stable);

    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        uint8_t bit = (uint8_t)(1u << i);
        if ((raw ^ d->raw) & bit) {
            d->since[i] = now_us;
        }
        // Unsigned subtraction handles timer wraparound.
        bool settled = (uint32_t)(now_us - d->since[i]) >= settle_us;
        bool down = (raw & bit) != 0;

        if (!(d->stable & bit)) {
            if (down && settled) {
                d->stable |= bit;
                d->pending &= (uint8_t)~bit;
                out.pressed |= bit;
            } else if (!down && settled && (d->pending & bit)) {
                d->pending &= (uint8_t)~bit;
                out.pressed |= bit;
                out.released |= bit;
            }
        } else if (!down && settled) {
            d->stable &= (uint8_t)~bit;
            out.released |= bit;
        }
    }
    d->raw = raw;
    out.held = d->stable;
    return out;
}
