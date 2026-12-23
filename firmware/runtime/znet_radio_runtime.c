// SPDX-License-Identifier: Apache-2.0
//
// The runtime binding of the zrb_* seams (plan row N88). See
// znet_radio_runtime.h for the boot order and the saved selection, and
// znet_radio_board.h for what each seam must do.
//
// Lock order, outermost first:
//   1. the serial lock (zrb_serial_lock), held for one adapter entry. It is a
//      mutex and leaves interrupts on: an entry runs driver calls that take tens
//      of milliseconds and need the interrupts of the CYW43 driver;
//   2. the saved-selection lock, taken inside zrb_saved_selection() and
//      zrb_busy_probe(), which run inside an entry, and by the Settings calls;
//   3. the CYW43 and lwIP thread lock (CYW43_THREAD_ENTER), taken inside the
//      station, access point and DHCP calls and never held across them.
// No seam waits for core 1 while it holds one of these, so a core 1 caller
// that is waiting for core 0 (znet_radio_dispatch.c) never blocks the serial
// lock.

#include <stdbool.h>
#include <string.h>

#include "pico/multicore.h"
#include "pico/sync.h"
#include "pico/time.h"

#include "cyw43.h"
#include "dhcpserver.h"
#include "lwip/ip_addr.h"

#include "../net/ap.h"
#include "../net/radio_rules.h"
#include "znet_radio_board.h"
#include "znet_radio_runtime.h"

#ifndef ZNR_HOTSPOT_ONLY
#define ZNR_HOTSPOT_ONLY 0 // as znet_radio.h
#endif

// DHCP owner (see znet_radio_runtime.h). The N50 baseline is the driver-owned
// AP server; zrb_dhcp_start is the N88 runtime-owned experimental start of that
// server API. With the stock netutils start enabled in the pinned driver
// (CYW43_NETUTILS=1), the driver starts its own server on port 67 when the AP
// comes up, and zrb_dhcp_start would collide with it. Such a build must define
// ZRB_STOCK_AP_DHCP_OFF, which it may only do once that stock start is removed
// from the driver's AP path.
#if defined(CYW43_NETUTILS) && CYW43_NETUTILS && !defined(ZRB_STOCK_AP_DHCP_OFF)
#error "CYW43_NETUTILS=1 starts a second AP DHCP server on port 67; disable the stock start (define ZRB_STOCK_AP_DHCP_OFF) first"
#endif

// The transfer table (N42, xfer.rs) and the scan table (N25) report their live
// state through these FFI calls. They take no lock of this file.
uint32_t znx_xfer_live_count(void);
uint32_t znx_xfer_held(void);
uint32_t znx_scan_running(void *c);

// The country code of the radio: the worldwide code of zeniba_net_service.c
// (ZNS_COUNTRY). A port may define ZRB_COUNTRY; the two must agree.
#ifndef ZRB_COUNTRY
#define ZRB_COUNTRY ((uint32_t)'X' | ((uint32_t)'X' << 8))
#endif

// ---- state ---------------------------------------------------------------------

static struct {
    bool init;
    mutex_t serial;
    spin_lock_t *saved_lock;
    bool serial_held;        // a lock call took the serial lock; its unlock releases it
    uint32_t epoch;          // the last VM epoch handed out
    uint32_t (*settings_busy)(void);
    dhcp_server_t dhcp;      // the access point's DHCP server, AP-only
    bool dhcp_up;            // dhcp is initialised and owned by zrb_dhcp_start
    // The saved selection. Present only with a usable SSID; the key is wiped
    // on replacement and on forget.
    bool saved_present;
    uint8_t saved_ssid_len;
    uint8_t saved_ssid[ZRB_SAVED_SSID_MAX];
    uint8_t saved_key_len;
    uint8_t saved_key[ZRB_SAVED_KEY_MAX];
} R;

static void wipe(void *p, size_t n) {
    volatile uint8_t *q = (volatile uint8_t *)p;
    while (n--) {
        *q++ = 0;
    }
}

static void wipe_saved(void) {
    wipe(R.saved_ssid, sizeof R.saved_ssid);
    wipe(R.saved_key, sizeof R.saved_key);
    R.saved_ssid_len = 0;
    R.saved_key_len = 0;
    R.saved_present = false;
}

// ---- lifecycle ---------------------------------------------------------------------

bool znr_radio_runtime_init(void) {
    if (R.init) {
        return false;
    }
    int saved = spin_lock_claim_unused(true);
    if (saved < 0) {
        return false;
    }
    mutex_init(&R.serial);
    R.saved_lock = spin_lock_instance((uint)saved);
    R.init = true;
    return true;
}

// ---- saved selection -----------------------------------------------------------------

bool znr_radio_runtime_save_selection(const uint8_t *ssid, size_t ssid_len, const uint8_t *key,
    size_t key_len) {
    // Before init there is no lock: refuse, so nothing is stored unguarded. An
    // access point only build joins no network, so it keeps no key either.
    if (!R.init || ZNR_HOTSPOT_ONLY) {
        return false;
    }
    // A refused replacement leaves the record as it was.
    if (ssid == NULL || ssid_len == 0 || ssid_len > ZRB_SAVED_SSID_MAX ||
        key_len > ZRB_SAVED_KEY_MAX || (key == NULL && key_len != 0)) {
        return false;
    }
    uint32_t irq = spin_lock_blocking(R.saved_lock);
    wipe_saved();
    memcpy(R.saved_ssid, ssid, ssid_len);
    R.saved_ssid_len = (uint8_t)ssid_len;
    if (key_len != 0) {
        memcpy(R.saved_key, key, key_len);
    }
    R.saved_key_len = (uint8_t)key_len;
    R.saved_present = true;
    spin_unlock(R.saved_lock, irq);
    return true;
}

void znr_radio_runtime_forget_selection(void) {
    if (!R.init) {
        wipe_saved(); // no lock before init; nothing can be reading the record
        return;
    }
    uint32_t irq = spin_lock_blocking(R.saved_lock);
    wipe_saved();
    spin_unlock(R.saved_lock, irq);
}

bool znr_radio_runtime_selection_names(const uint8_t *ssid, size_t ssid_len) {
    if (!R.init || ssid == NULL || ssid_len == 0 || ssid_len > ZRB_SAVED_SSID_MAX) {
        return false;
    }
    bool names = false;
    uint32_t irq = spin_lock_blocking(R.saved_lock);
    if (R.saved_present && R.saved_ssid_len == ssid_len &&
        memcmp(R.saved_ssid, ssid, ssid_len) == 0) {
        names = true;
    }
    spin_unlock(R.saved_lock, irq);
    return names;
}

void znr_radio_runtime_bind_settings(uint32_t (*busy)(void)) {
    R.settings_busy = busy;
}

// ---- the zrb_* seams -----------------------------------------------------------------

// Paired by serial_held. A lock taken before init takes nothing, so no lock
// pointer is dereferenced, and its unlock releases nothing. Adapter entries
// refuse before init (zrb_ready), so this path is not reached in use; it is
// kept safe if one is. After init the lock is real and not recursive.
void zrb_serial_lock(void) {
    if (!R.init) {
        R.serial_held = false;
        return;
    }
    mutex_enter_blocking(&R.serial);
    R.serial_held = true;
}

void zrb_serial_unlock(void) {
    if (!R.serial_held) {
        return;
    }
    R.serial_held = false;
    mutex_exit(&R.serial);
}

// The runtime is initialised: the adapter may run. Every adapter entry checks
// this first (dispatch and board start), so none reaches the serial lock early.
bool zrb_ready(void) {
    return R.init;
}

uint32_t zrb_core(void) {
    return get_core_num();
}

uint32_t zrb_now_ms(void) {
    return to_ms_since_boot(get_absolute_time());
}

// A new VM gets the next epoch. The counter counts up to 0xFFFFFFFF and then
// wraps to 1, so zero is never handed out. An epoch value repeats only after
// 2^32 VMs within one boot.
uint32_t zrb_vm_epoch(void) {
    if (++R.epoch == 0) {
        ++R.epoch;
    }
    return R.epoch;
}

cyw43_t *zrb_cyw43(void) {
    return &cyw43_state;
}

uint32_t zrb_country(void) {
    return ZRB_COUNTRY;
}

// The probe bits the rules need, read now. TRAFFIC covers live transfers and
// held transfer slots; sockets are not yet in the probe (see the N88 notes).
uint32_t zrb_busy_probe(void) {
    // Before init the saved record and the Settings state are unknown: report
    // every blocking state, so no switch runs.
    if (!R.init) {
        return ZNX_RADIO_PROBE_TRAFFIC | ZNX_RADIO_PROBE_SCAN_BUSY | ZNX_RADIO_PROBE_TRIAL |
            ZNX_RADIO_PROBE_WRITING;
    }
    uint32_t bits = 0;
    if (znx_xfer_live_count() != 0 || znx_xfer_held() != 0) {
        bits |= ZNX_RADIO_PROBE_TRAFFIC;
    }
    if (znx_scan_running(NULL) != 0) {
        bits |= ZNX_RADIO_PROBE_SCAN_BUSY;
    }
    if (R.settings_busy != NULL) {
        bits |= R.settings_busy() & (ZNX_RADIO_PROBE_TRIAL | ZNX_RADIO_PROBE_WRITING);
    } else {
        bits |= ZNX_RADIO_PROBE_TRIAL | ZNX_RADIO_PROBE_WRITING; // fail closed
    }
    uint32_t irq = spin_lock_blocking(R.saved_lock);
    if (R.saved_present) {
        bits |= ZNX_RADIO_PROBE_SAVED;
    }
    spin_unlock(R.saved_lock, irq);
    return bits;
}

// Copies the record out. Each length is checked against its bound before the
// copy, so nothing beyond the declared buffers is written; any other state
// writes nothing and returns false, with out zeroed.
bool zrb_saved_selection(zrb_saved_t *out) {
    memset(out, 0, sizeof *out);
    if (!R.init) {
        return false; // no lock before init: no selection is reported
    }
    bool ok = false;
    uint32_t irq = spin_lock_blocking(R.saved_lock);
    if (R.saved_present && R.saved_ssid_len >= 1 && R.saved_ssid_len <= ZRB_SAVED_SSID_MAX &&
        R.saved_key_len <= ZRB_SAVED_KEY_MAX) {
        out->ssid_len = R.saved_ssid_len;
        memcpy(out->ssid, R.saved_ssid, R.saved_ssid_len);
        out->key_len = R.saved_key_len;
        if (R.saved_key_len != 0) {
            memcpy(out->key, R.saved_key, R.saved_key_len);
        }
        ok = true;
    }
    spin_unlock(R.saved_lock, irq);
    return ok;
}

// The access point's DHCP server, AP-only: bound to port 67 on the netif that
// holds 192.168.4.1/24 and nowhere else (N50). Atomic: on failure the server
// is deinitialised here, so no state or UDP PCB is left for the caller to undo.
// Idempotent: a start while the server is up returns 0 without a second init,
// so a second init can never leave the first server's PCB orphaned on port 67.
int zrb_dhcp_start(void) {
    ip_addr_t ip;
    ip_addr_t nm;
    IP_ADDR4(&ip, 192, 168, 4, 1);  // ZN_AP_ADDRESS_HOST
    IP_ADDR4(&nm, 255, 255, 255, 0); // ZN_AP_NETMASK_HOST
    CYW43_THREAD_ENTER;
    if (R.dhcp_up) {
        CYW43_THREAD_EXIT;
        return 0;
    }
    dhcp_server_init(&R.dhcp, &ip, &nm);
    int status = dhcp_server_status(&R.dhcp);
    if (status != 0) {
        dhcp_server_deinit(&R.dhcp);
    } else {
        R.dhcp_up = true;
    }
    CYW43_THREAD_EXIT;
    return status;
}

// Idempotent: stopping a server that is not up does nothing harmful.
void zrb_dhcp_stop(void) {
    CYW43_THREAD_ENTER;
    dhcp_server_deinit(&R.dhcp);
    R.dhcp_up = false;
    CYW43_THREAD_EXIT;
}

#if ZNR_HOTSPOT_ONLY
// A phone found every address leased. Most phones leave without a word, so an address
// can belong to one that is gone. The radio knows who is connected. It is asked once
// for each DISCOVER that got no answer, and without its list no lease changes hands.
void zrb_dhcp_reuse(void) {
    uint8_t phones[8 * 6];
    int n = (int)(sizeof phones / 6);
    CYW43_THREAD_ENTER;
    if (R.dhcp_up && dhcp_server_waiting(&R.dhcp)) {
        if (cyw43_ll_wifi_ap_get_stas(&zrb_cyw43()->cyw43_ll, &n, phones) != 0 || n < 0) {
            n = 0;
        }
        dhcp_server_reuse(&R.dhcp, phones, (size_t)n);
    }
    CYW43_THREAD_EXIT;
}

// cyw43_deinit() drops both interfaces, takes the chip's power and resets the
// driver. After a failed firmware load it returns at once and leaves the power on,
// so the pin is driven here as well. Then both are read back. The driver's buffer of
// the bus still has the frame with the key, so it is wiped (ctf12-cyw43-ap.patch).
void zeniba_ll_wipe(cyw43_ll_t *ll);

bool zrb_radio_off(void) {
    CYW43_THREAD_ENTER;
    cyw43_t *self = zrb_cyw43();
    cyw43_deinit(self);
    // A bus start that failed keeps its PIO and DMA claims past cyw43_deinit(),
    // which returns at once then. A released bus is left alone,
    cyw43_ll_deinit(&self->cyw43_ll);
    // and the next start must not use the window and counters of the failed one.
    cyw43_ll_init(&self->cyw43_ll, self);
    cyw43_hal_pin_low(CYW43_PIN_WL_REG_ON);
    zeniba_ll_wipe(&self->cyw43_ll);
    bool off = self->itf_state == 0 && cyw43_hal_pin_read(CYW43_PIN_WL_REG_ON) == 0;
    CYW43_THREAD_EXIT;
    if (off) {
        zrb_guard_end();
    }
    return off;
}
#endif
