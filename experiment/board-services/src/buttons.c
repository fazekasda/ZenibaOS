// SPDX-License-Identifier: Apache-2.0
#include "zb_buttons.h"

#include <string.h>

void zb_debounce_init(zb_debounce_t *d, uint8_t raw, uint32_t now_us, uint32_t settle_us) {
    memset(d, 0, sizeof *d);
    raw &= ZB_BUTTON_ALL;
    d->settle_us = settle_us;
    d->stable = raw;
    d->reported = raw;
    d->level = raw;
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        d->since[i] = now_us;
    }
}

static void drop(zb_debounce_t *d, unsigned i, unsigned k, unsigned n) {
    zb_button_event_t *q = d->queue[i];
    memmove(&q[k], &q[k + n], (d->count[i] - k - n) * sizeof q[0]);
    d->count[i] = (uint8_t)(d->count[i] - n);
}

static void push(zb_debounce_t *d, unsigned i, bool down, uint32_t edge_us) {
    zb_button_event_t *q = d->queue[i];
    if (d->count[i] == ZB_BUTTON_QUEUE) {
        // Events alternate, so a full queue of an even size holds at least
        // one press followed by its release. Drop the oldest such tap whole:
        // the remaining events still alternate and keep their own times.
        for (unsigned k = 0; k + 1 < d->count[i]; k++) {
            if (q[k].down && !q[k + 1].down) {
                drop(d, i, k, 2);
                break;
            }
        }
        if (d->lost_taps != UINT32_MAX) {
            d->lost_taps++;
        }
        d->lost_mask |= zb_button_bit(i);
    }
    q[d->count[i]++] = (zb_button_event_t){.edge_us = edge_us, .down = down};
}

// The recorded level of button i was in place from since[i] until now_us.
// Accept it if that lasted settle_us and it differs from the debounced level.
static void judge(zb_debounce_t *d, unsigned i, uint32_t now_us) {
    uint8_t bit = zb_button_bit(i);
    // Unsigned subtraction handles timer wraparound.
    if (!((d->level ^ d->stable) & bit) || (uint32_t)(now_us - d->since[i]) < d->settle_us) {
        return;
    }
    bool down = (d->level & bit) != 0;
    d->stable ^= bit;
    push(d, i, down, d->since[i]);
}

static void record(zb_debounce_t *d, unsigned i, bool down, uint32_t now_us) {
    uint8_t bit = zb_button_bit(i);
    d->level = (uint8_t)(down ? (d->level | bit) : (d->level & ~bit));
    d->since[i] = now_us;
}

static void resync(zb_debounce_t *d, unsigned i, bool down, uint32_t now_us) {
    record(d, i, down, now_us);
    if (d->resyncs != UINT32_MAX) {
        d->resyncs++;
    }
}

zb_latch_result_t zb_debounce_latched(zb_debounce_t *d, unsigned index, uint32_t latches,
                                      bool pin_high, uint32_t now_us) {
    latches &= ZB_GPIO_EDGE_FALL | ZB_GPIO_EDGE_RISE;
    if (index >= ZB_BUTTON_COUNT || !latches) {
        return ZB_LATCH_NONE;
    }
    bool down = !pin_high;
    bool recorded_down = (d->level & zb_button_bit(index)) != 0;
    if (latches == (ZB_GPIO_EDGE_FALL | ZB_GPIO_EDGE_RISE)) {
        // At least two transitions at unknown times.
        resync(d, index, down, now_us);
        return ZB_LATCH_RESYNC;
    }
    bool latch_down = latches == ZB_GPIO_EDGE_FALL;
    if (latch_down != down) {
        // A further transition came after the acknowledge. Its latch is set
        // again and raises another interrupt.
        resync(d, index, down, now_us);
        return ZB_LATCH_RESYNC;
    }
    if (recorded_down == down) {
        // Only one transition since the last acknowledge, and a poll already
        // saw its result and resynchronized to it. Keep the poll's time.
        return ZB_LATCH_SEEN;
    }
    judge(d, index, now_us);
    record(d, index, down, now_us);
    return ZB_LATCH_EDGE;
}

zb_buttons_t zb_debounce_poll(zb_debounce_t *d, uint8_t raw, uint8_t unsure, uint32_t now_us) {
    zb_buttons_t out = {0};
    raw &= ZB_BUTTON_ALL;
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        uint8_t bit = zb_button_bit(i);
        if (unsure & bit) {
            // A latch was set while the pins were sampled, so the level read
            // proves nothing. The caller passes that latch after this call.
        } else if ((raw ^ d->level) & bit) {
            // A transition no latch has reported yet. Its time is unknown.
            resync(d, i, (raw & bit) != 0, now_us);
        } else {
            judge(d, i, now_us);
        }
        if (d->count[i] == 0) {
            continue;
        }
        // Events alternate, so a second one is the opposite of the first:
        // a tap, or a release and a new press.
        unsigned n = d->count[i] > 1 ? 2u : 1u;
        for (unsigned k = 0; k < n; k++) {
            zb_button_event_t e = d->queue[i][k];
            if (e.down) {
                out.pressed |= bit;
                out.press_edge_us[i] = e.edge_us;
                d->reported |= bit;
            } else {
                out.released |= bit;
                out.release_edge_us[i] = e.edge_us;
                d->reported &= (uint8_t)~bit;
            }
        }
        drop(d, i, 0, n);
        if (d->count[i]) {
            out.queued |= bit;
        }
    }
    out.held = d->reported;
    out.lost = d->lost_mask;
    d->lost_mask = 0;
    return out;
}
