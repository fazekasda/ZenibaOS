// SPDX-License-Identifier: Apache-2.0
#include "zeniba_stuck.h"

#include <string.h>

zhs_action_t zhs_hold(zhs_hold_t *h, bool home, uint32_t seq, uint32_t now_us) {
    if (seq == 0 || !home) {
        // Released after 10 s in the same callback: a native call that no
        // interrupt and no abort reaches. A release with HOME down would boot
        // into BOOTSEL, so the reboot waits for it.
        zhs_action_t act = seq != 0 && seq == h->seq && h->stage == 3 ? ZHS_REBOOT : ZHS_NONE;
        memset(h, 0, sizeof(*h));
        return act;
    }
    if (seq != h->seq) {
        h->seq = seq;
        h->since = now_us;
        h->stage = 0;
        return ZHS_NONE;
    }
    // Unsigned, so a wrap of the timer is harmless.
    uint32_t held = now_us - h->since;
    if (h->stage == 0 && held >= ZHS_INTERRUPT_US) {
        h->stage = 1;
        return ZHS_INTERRUPT;
    }
    if (h->stage == 1 && held >= ZHS_ABORT_US) {
        h->stage = 2;
        return ZHS_ABORT;
    }
    if (h->stage == 2 && held >= ZHS_REBOOT_US) {
        h->stage = 3;
    }
    return ZHS_NONE;
}

zhs_action_t zhs_worker(zhs_worker_t *w, uint32_t gen, uint32_t now_us) {
    if (gen == 0 || gen != w->gen) {
        memset(w, 0, sizeof(*w));
        w->gen = gen;
        w->at = now_us;
        return ZHS_NONE;
    }
    if (w->offered || now_us - w->at < (w->tries == 0 ? ZHS_GRACE_US : ZHS_RETRY_US)) {
        return ZHS_NONE;
    }
    w->at = now_us;
    if (w->tries < ZHS_RETRIES) {
        w->tries++;
        return ZHS_INTERRUPT;
    }
    w->offered = true;
    return ZHS_OFFER;
}
