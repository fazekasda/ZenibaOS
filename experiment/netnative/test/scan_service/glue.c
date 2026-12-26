// SPDX-License-Identifier: Apache-2.0
//
// N26 differential glue: the binding with the Rust rules and a counting
// station port over drv.c, exported for diff.py (ctypes).
#include <string.h>

#include "drv.h"
#include "scan.h"
#include "scan_service.h"

void zr_scan_reinit(void);
int32_t zr_scan_request(void *, int, const zn_scan_station_t *, int, uint32_t *);
void zr_scan_started(void *, uint32_t, int32_t, int32_t, uint32_t, const zn_scan_station_t *, zn_scan_effects_t *);
void zr_scan_ended(void *, uint32_t, int32_t, const zn_scan_station_t *, zn_scan_effects_t *);
void zr_scan_cancel(void *, uint32_t, const zn_scan_station_t *, zn_scan_effects_t *);
void zr_scan_reset(void *, const zn_scan_station_t *, zn_scan_effects_t *);
int32_t zr_scan_state(void *, uint32_t, uint32_t *, int32_t *);
uint32_t zr_scan_running(void *);

static const zn_scan_rules_t rules = {
    NULL, zr_scan_request, zr_scan_started, zr_scan_ended, zr_scan_cancel,
    zr_scan_reset, zr_scan_state, zr_scan_running,
};

int glue_ups, glue_downs;

static void rd(void *c, zn_scan_station_t *o) {
    (void)c;
    o->ap = 0;
    o->active = (uint8_t)drv_st.active;
    o->status = drv_st.status;
    o->epoch = drv_st.epoch;
}

static int set(void *c, int on) {
    (void)c;
    if (on) glue_ups++; else glue_downs++;
    drv_set_active(on);
    return 0;
}

static void note(void *c, uint32_t r) {
    (void)c;
    (void)r;
}

static const zn_scan_station_port_t port = {NULL, rd, set, note};

void glue_init(void) {
    zn_scan_reset(0);
    drv_reset();
    zr_scan_reinit();
    zn_scansvc_init(&rules, &port);
    zn_scansvc_open();
    glue_ups = glue_downs = 0;
}
