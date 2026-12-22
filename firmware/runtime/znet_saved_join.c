// SPDX-License-Identifier: Apache-2.0
//
// The pending saved record of a join that saves (N92). See znet_saved_join.h for the
// rules; this file only applies them. No logging: the copy holds a key.

#include "znet_saved_join.h"

#include <string.h>

// The volatile writes keep the compiler from dropping the wipe of a dead copy.
static void wipe(void *p, size_t n) {
    volatile uint8_t *q = (volatile uint8_t *)p;
    while (n--) {
        *q++ = 0;
    }
}

void znr_saved_join_drop(znr_saved_join_t *p) {
    wipe(p, sizeof *p); // clears armed, n, the lengths and both buffers
}

bool znr_saved_join_pending(const znr_saved_join_t *p) {
    return p->armed || p->unstaged;
}

void znr_saved_join_start(znr_saved_join_t *p, bool arm, uint32_t n, const uint8_t *ssid,
    size_t sl, const uint8_t *key, size_t kl) {
    znr_saved_join_drop(p);
    if (!arm) {
        return;
    }
    if (n == 0 || ssid == NULL || sl == 0 || sl > ZNR_SJ_SSID_MAX || kl > ZNR_SJ_KEY_MAX ||
        (key == NULL && kl != 0)) {
        // The trial runs but its values cannot be copied. Its commit must not leave the old
        // record behind, so the trial is tracked without a copy (see settle).
        p->unstaged = true;
        p->n = n;
        return;
    }
    memcpy(p->ssid, ssid, sl);
    p->ssid_len = (uint8_t)sl;
    if (kl != 0) {
        memcpy(p->key, key, kl);
    }
    p->key_len = (uint8_t)kl;
    p->n = n;
    p->armed = true;
}

void znr_saved_join_settle(znr_saved_join_t *p, const znr_saved_join_ops_t *ops, bool have,
    uint32_t n, uint8_t phase) {
    if (!p->armed && !p->unstaged) {
        return;
    }
    if (!have || n != p->n) {
        // The trial was replaced or ended. A profile write runs only in the poll, which
        // settles right after it, so a trial that is gone before its settle wrote
        // nothing: the committed record stays and the copy goes.
        znr_saved_join_drop(p);
        return;
    }
    switch (phase) {
    case ZWN_T_JOINING:
        return; // still pending
    case ZWN_T_SAVED:
        if (p->armed) {
            ops->store(p->ssid, p->ssid_len, p->key, p->key_len);
        } else {
            // Saved with no copy to record: the committed record would name the old network.
            ops->forget();
        }
        break;
    case ZWN_T_NOT_SAVED:
        // The save may have partly run: the record cannot be trusted.
        ops->forget();
        break;
    default:
        // Failed, cancelled, or connected without a save: no profile write.
        break;
    }
    znr_saved_join_drop(p);
}
