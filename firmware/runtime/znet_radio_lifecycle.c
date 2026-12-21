// SPDX-License-Identifier: Apache-2.0
//
// The production lifecycle of the radio runtime (plan row N89). See
// znet_radio_lifecycle.h for the boot sequence, the core 0 rules and the Settings
// hooks. Compiled only with ZNR_RADIO_LIFECYCLE=1; the image links it with that
// option only once its gated row enables it.

#include "znet_radio_lifecycle.h"

#if ZNR_RADIO_LIFECYCLE

#include <stdbool.h>
#include <string.h>

#include "../net/radio_rules.h"
#include "znet_radio.h"
#include "znet_radio_board.h"
#include "znet_radio_dispatch.h"
#include "znet_radio_runtime.h"
#include "znet_radio_service.h"
#include "zeniba_wifi_native.h"

// Settings state (zeniba_net_service.c, firmware/net/profile_vfs.c). Read-only
// here: the trial and the profile transaction are changed only by their owners.
int znx_wifi_trial(zwn_trial_t *out);
int zpv_writing(void);

static struct {
    bool bound;                 // the table is bound and the core 0 poll runs
    bool stopped;               // quiesce ran: the table stays unbound
    bool poll_seen;             // last_poll_ms holds a poll time
    uint32_t last_poll_ms;
    znr_lifecycle_stats_t stats;
} L;

// ---- boot ---------------------------------------------------------------------

static void refuse_boot(void) {
    L.stats.boot_failed++;
    znr_bind(NULL, NULL); // fail closed: whatever was bound before is removed
}

int znr_lifecycle_boot(void) {
    if (zrb_core() != ZRB_HW_CORE || L.bound || L.stopped) {
        L.stats.boot_refused++;
        return ZNR_E_INVAL;
    }
    if (!znr_radio_runtime_init()) {
        refuse_boot();
        return ZNR_E_INVAL;
    }
    znr_radio_runtime_bind_settings(znr_lifecycle_settings_busy);
    int rc = znr_radio_board_start();
    if (rc != ZNR_OK) {
        refuse_boot();
        return rc;
    }
    znr_bind(znr_radio_dispatch_table(), NULL);
    L.bound = true;
    L.stats.boots++;
    return ZNR_OK;
}

bool znr_lifecycle_bound(void) {
    return L.bound;
}

// ---- core 0 poll -----------------------------------------------------------------

void znr_lifecycle_poll(void) {
    if (!L.bound) {
        return;
    }
    if (zrb_core() != ZRB_HW_CORE) {
        L.stats.poll_wrong_core++;
        return;
    }
    uint32_t now = zrb_now_ms();
    if (L.poll_seen) {
        uint32_t gap = now - L.last_poll_ms;
        if (gap > L.stats.max_poll_gap_ms) {
            L.stats.max_poll_gap_ms = gap;
        }
    }
    L.poll_seen = true;
    L.last_poll_ms = now;
    L.stats.polls++;
    znr_radio_dispatch_poll();
}

// ---- void lifecycle calls, core 0 directly ------------------------------------------

bool znr_lifecycle_quiesce(const znr_lifecycle_owner_t *owners, size_t n, uint8_t cause) {
    if (zrb_core() != ZRB_HW_CORE) {
        L.stats.quiesce_refused++;
        return false;
    }
    if (!L.bound) {
        // Nothing was bound, so no guest state or radio driver call exists.
        return true;
    }
    // A call core 1 posted but core 0 has not taken is never run from here on.
    if (znr_radio_dispatch_drop()) {
        L.stats.dropped++;
    }
    const znr_service_t *s = znr_radio_service_table();
    for (size_t i = 0; i < n; i++) {
        s->owner_stopped(NULL, owners[i].slot, owners[i].generation);
    }
    s->force_stop(NULL, cause);
    znr_bind(NULL, NULL);
    L.bound = false;
    L.stopped = true;
    L.stats.quiesces++;
    return true;
}

bool znr_lifecycle_vm_reset(void) {
    if (zrb_core() != ZRB_HW_CORE) {
        L.stats.vm_reset_refused++;
        return false;
    }
    if (znr_radio_dispatch_drop()) {
        L.stats.dropped++;
    }
    if (L.bound) {
        znr_radio_service_table()->reset(NULL);
    }
    L.stats.vm_resets++;
    return true;
}

// ---- Settings ----------------------------------------------------------------------

bool znr_lifecycle_saved_selected(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl) {
    if (znr_radio_runtime_save_selection(ssid, sl, key, kl)) {
        L.stats.saved_selected++;
        return true;
    }
    // A refused record must not leave the previous selection behind.
    znr_radio_runtime_forget_selection();
    L.stats.saved_refused++;
    return false;
}

void znr_lifecycle_saved_changed(void) {
    znr_radio_runtime_forget_selection();
    L.stats.saved_changed++;
}

uint32_t znr_lifecycle_settings_busy(void) {
    L.stats.settings_probes++;
    uint32_t bits = 0;
    zwn_trial_t trial;
    // Any nonzero answer counts as a trial: the fail-closed reading.
    if (znx_wifi_trial(&trial) != 0) {
        bits |= ZNX_RADIO_PROBE_TRIAL;
    }
    if (zpv_writing() != 0) {
        bits |= ZNX_RADIO_PROBE_WRITING;
    }
    return bits;
}

znr_lifecycle_stats_t znr_lifecycle_stats(void) {
    return L.stats;
}

#else

// The gate is off: the file has no content. A declaration keeps the translation
// unit non-empty for strict C compilers.
typedef int znr_lifecycle_compiled_out_t;

#endif // ZNR_RADIO_LIFECYCLE
