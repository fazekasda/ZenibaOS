// SPDX-License-Identifier: Apache-2.0
//
// Station admission (plan row N91). See znet_radio_admission.h for the policy,
// the lock order and the test seam.
//
// The word holds the whole state, so a check and its change are one atomic step:
//   bit 0       a radio transition holds admission;
//   bits 1..31  the number of Settings station calls that hold a count.
// A side sets its bit or count only when the other side's part is zero, with a
// compare-and-swap. A lost swap is retried from the value it returns, so the
// check is always made again on what is now stored.

#include "znet_radio_admission.h"

#include <stdatomic.h>
#include <string.h>

#define ADM_RADIO 1u
#define ADM_ONE_SETTINGS 2u
// The largest count the word holds. Far above any real nesting.
#define ADM_SETTINGS_MAX 0x7FFFFFFFu

static _Atomic uint32_t word;

static _Atomic uint32_t n_radio_admitted;
static _Atomic uint32_t n_radio_refused;
static _Atomic uint32_t n_settings_admitted;
static _Atomic uint32_t n_settings_refused;

static void bump(_Atomic uint32_t *c) {
    atomic_fetch_add_explicit(c, 1u, memory_order_relaxed);
}

// ---- radio side ------------------------------------------------------------------

bool znr_adm_radio_begin(void) {
    uint32_t w = atomic_load(&word);
    for (;;) {
        if ((w & ADM_RADIO) != 0) {
            return true; // the transition that holds it is still running
        }
        if ((w / ADM_ONE_SETTINGS) != 0) {
            bump(&n_radio_refused);
            return false;
        }
        ZNR_ADM_RACE_POINT();
        if (atomic_compare_exchange_weak(&word, &w, w | ADM_RADIO)) {
            bump(&n_radio_admitted);
            return true;
        }
    }
}

void znr_adm_radio_end(void) {
    atomic_fetch_and(&word, ~ADM_RADIO);
}

bool znr_adm_radio_active(void) {
    return (atomic_load(&word) & ADM_RADIO) != 0;
}

// ---- Settings side ---------------------------------------------------------------

bool znr_adm_settings_enter(void) {
    uint32_t w = atomic_load(&word);
    for (;;) {
        if ((w & ADM_RADIO) != 0 || (w / ADM_ONE_SETTINGS) >= ADM_SETTINGS_MAX) {
            bump(&n_settings_refused);
            return false;
        }
        ZNR_ADM_RACE_POINT();
        if (atomic_compare_exchange_weak(&word, &w, w + ADM_ONE_SETTINGS)) {
            bump(&n_settings_admitted);
            return true;
        }
    }
}

void znr_adm_settings_leave(void) {
    uint32_t w = atomic_load(&word);
    for (;;) {
        if ((w / ADM_ONE_SETTINGS) == 0) {
            return; // no count held: nothing to give back
        }
        if (atomic_compare_exchange_weak(&word, &w, w - ADM_ONE_SETTINGS)) {
            return;
        }
    }
}

uint32_t znr_adm_settings_count(void) {
    return atomic_load(&word) / ADM_ONE_SETTINGS;
}

#if ZNR_HOTSPOT_ONLY
// The access point holds admission for as long as it is up (CTF12).
static const char REFUSED_TEXT[] =
    "An app uses the radio for its own network. Stop the app in Processes, then try again.";
#else
static const char REFUSED_TEXT[] =
    "The radio is changing its network. Try again when it has settled.";
#endif

void znr_adm_settings_refuse(zwn_err_t *err) {
    memset(err, 0, sizeof *err);
    err->kind = ZWN_E_WIFI;
    err->len = (uint16_t)(sizeof REFUSED_TEXT - 1);
    memcpy(err->text, REFUSED_TEXT, sizeof REFUSED_TEXT - 1);
}

void znr_adm_settings_refuse_outcome(zwn_outcome_t *out) {
    memset(out, 0, sizeof *out);
    out->state = ZWN_REFUSED;
    out->reason_len = (uint16_t)(sizeof REFUSED_TEXT - 1);
    memcpy(out->reason, REFUSED_TEXT, sizeof REFUSED_TEXT - 1);
}

znr_adm_stats_t znr_adm_stats(void) {
    znr_adm_stats_t s;
    s.radio_admitted = atomic_load_explicit(&n_radio_admitted, memory_order_relaxed);
    s.radio_refused = atomic_load_explicit(&n_radio_refused, memory_order_relaxed);
    s.settings_admitted = atomic_load_explicit(&n_settings_admitted, memory_order_relaxed);
    s.settings_refused = atomic_load_explicit(&n_settings_refused, memory_order_relaxed);
    return s;
}
