/* N84: the production radio FFI, built from firmware/src/net and called from C.
 *
 * run.sh builds the Rust files unchanged, with a harness that exports the
 * layout and constant tables below. This file checks: the header's records and
 * constants against the Rust side, the uninitialized and single-init rules
 * (including the revived-grant regression), the stale and foreign refusals,
 * a protected hotspot cycle through the driver actions, the release, the VM
 * reset rules and the input validation. */
#include "radio_rules.h"

#include <stddef.h>
#include <stdio.h>
#include <string.h>

/* Provided by the harness (run.sh): the Rust side's values, in fixed order. */
int32_t harness_layout(uint32_t *out, uint32_t cap);
int32_t harness_constants(int32_t *out, uint32_t cap);

static int failures;
#define CHECK(x)                                                                 \
    do {                                                                         \
        if (!(x)) {                                                              \
            failures++;                                                          \
            fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #x);                 \
        }                                                                        \
    } while (0)

/* Answer each driver action as a good driver would, until the machine waits. */
static int drive(znx_radio_action_t *act, uint32_t now, uint32_t probe) {
    int steps = 0;
    while (act->kind != ZNX_RADIO_ACT_NONE && steps++ < 16) {
        znx_radio_event_t ev;
        memset(&ev, 0, sizeof ev);
        switch (act->kind) {
        case ZNX_RADIO_ACT_RESET_SCAN: ev.kind = ZNX_RADIO_EV_SCAN_IDLE; break;
        case ZNX_RADIO_ACT_RETIRE: ev.kind = ZNX_RADIO_EV_RETIRED; break;
        case ZNX_RADIO_ACT_STOP_STATION:
        case ZNX_RADIO_ACT_STOP_AP: ev.kind = ZNX_RADIO_EV_STOPPED; ev.flag = 1; break;
        case ZNX_RADIO_ACT_CLEAR: ev.kind = ZNX_RADIO_EV_CLEARED; break;
        case ZNX_RADIO_ACT_START_STATION:
            ev.kind = ZNX_RADIO_EV_STATION_UP; ev.epoch = act->epoch; ev.station = 1; break;
        case ZNX_RADIO_ACT_START_AP:
            ev.kind = ZNX_RADIO_EV_AP_UP; ev.epoch = act->epoch; ev.ap = 1;
            ev.protected = act->protected; ev.dhcp_ap_only = 1; break;
        default: return 0; /* reboot or unexpected */
        }
        if (znx_radio_event(&ev, now, probe, act) != ZNX_RADIO_OK) return 0;
    }
    return act->kind == ZNX_RADIO_ACT_NONE;
}

static int check_layout(void) {
    /* The order matches layout() in the harness. */
    uint32_t rust[29];
    uint32_t n = (uint32_t)harness_layout(rust, 29);
    uint32_t c[] = {
        sizeof(znx_radio_grant_t), sizeof(znx_radio_action_t),
        sizeof(znx_radio_event_t), sizeof(znx_radio_report_t),
        offsetof(znx_radio_grant_t, slot), offsetof(znx_radio_grant_t, takeover),
        offsetof(znx_radio_grant_t, generation), offsetof(znx_radio_grant_t, sequence),
        offsetof(znx_radio_action_t, kind), offsetof(znx_radio_action_t, protected),
        offsetof(znx_radio_action_t, epoch),
        offsetof(znx_radio_event_t, kind), offsetof(znx_radio_event_t, station),
        offsetof(znx_radio_event_t, ap), offsetof(znx_radio_event_t, flag),
        offsetof(znx_radio_event_t, protected), offsetof(znx_radio_event_t, dhcp_ap_only),
        offsetof(znx_radio_event_t, cause), offsetof(znx_radio_event_t, torn_address),
        offsetof(znx_radio_event_t, torn_route), offsetof(znx_radio_event_t, torn_dns),
        offsetof(znx_radio_event_t, epoch), offsetof(znx_radio_event_t, dhcp_status),
        offsetof(znx_radio_report_t, outcome), offsetof(znx_radio_report_t, detail),
        offsetof(znx_radio_report_t, cause), offsetof(znx_radio_report_t, mode),
        offsetof(znx_radio_report_t, has_grant), offsetof(znx_radio_report_t, grant),
    };
    int ok = n == sizeof c / sizeof c[0];
    for (uint32_t i = 0; ok && i < n; i++) {
        if (rust[i] != c[i]) {
            fprintf(stderr, "layout entry %u: Rust %u, C %u\n", (unsigned)i,
                    (unsigned)rust[i], (unsigned)c[i]);
            ok = 0;
        }
    }
    CHECK(ok);
    return ok;
}

static int check_constants(void) {
    /* The order matches constants() in the harness. */
    int32_t rust[44];
    uint32_t n = (uint32_t)harness_constants(rust, 44);
    int32_t c[] = {
        ZNX_RADIO_OK, ZNX_RADIO_E_BUSY, ZNX_RADIO_E_PERM, ZNX_RADIO_E_INVAL, ZNX_RADIO_E_NOMEM,
        ZNX_RADIO_PROBE_TRAFFIC, ZNX_RADIO_PROBE_TRIAL, ZNX_RADIO_PROBE_WRITING,
        ZNX_RADIO_PROBE_SCAN_BUSY, ZNX_RADIO_PROBE_SAVED,
        ZNX_RADIO_TARGET_OFF, ZNX_RADIO_TARGET_STATION, ZNX_RADIO_TARGET_HOTSPOT,
        ZNX_RADIO_ACT_NONE, ZNX_RADIO_ACT_RESET_SCAN, ZNX_RADIO_ACT_RETIRE,
        ZNX_RADIO_ACT_STOP_STATION, ZNX_RADIO_ACT_STOP_AP, ZNX_RADIO_ACT_CLEAR,
        ZNX_RADIO_ACT_START_STATION, ZNX_RADIO_ACT_START_AP, ZNX_RADIO_ACT_REBOOT,
        ZNX_RADIO_EV_SCAN_IDLE, ZNX_RADIO_EV_RETIRED, ZNX_RADIO_EV_STOPPED,
        ZNX_RADIO_EV_CLEARED, ZNX_RADIO_EV_STATION_UP, ZNX_RADIO_EV_STATION_FAILED,
        ZNX_RADIO_EV_AP_UP, ZNX_RADIO_EV_AP_FAILED,
        ZNX_RADIO_OUT_READY, ZNX_RADIO_OUT_ABORTED, ZNX_RADIO_OUT_FAILED,
        ZNX_RADIO_OUT_STOPPED, ZNX_RADIO_OUT_REBOOT,
        ZNX_RADIO_ABORT_SCAN_STALLED, ZNX_RADIO_ABORT_AUTHORITY, ZNX_RADIO_ABORT_BUSY,
        ZN_LINK_CAUSE_SHUTDOWN, ZN_LINK_CAUSE_REQUESTED,
        ZN_LINK_MODE_OFF, ZN_LINK_MODE_STATION, ZN_LINK_MODE_HOTSPOT,
        ZN_LINK_PHASE_STOPPING,
    };
    int ok = n == sizeof c / sizeof c[0];
    for (uint32_t i = 0; ok && i < n; i++) {
        if (rust[i] != c[i]) {
            fprintf(stderr, "constant entry %u: Rust %d, C %d\n", (unsigned)i,
                    (int)rust[i], (int)c[i]);
            ok = 0;
        }
    }
    CHECK(ok);
    return ok;
}

int main(void) {
    znx_radio_action_t act;
    znx_radio_grant_t app, again, tmp, g2;
    znx_radio_report_t rep;
    uint8_t fresh = 0;
    uint32_t flags = 0xffffffffu;

    check_layout();
    check_constants();

    /* Before init: every call refuses, and no output is written. */
    memset(&act, 0, sizeof act);
    CHECK(znx_radio_claim(0, 1, 1, &app, &fresh) == ZNX_RADIO_E_INVAL);
    CHECK(znx_radio_holder(&tmp) == 0);
    CHECK(znx_radio_take_report(&rep) == 0);
    CHECK(znx_radio_flags(&flags) == ZNX_RADIO_E_INVAL && flags == 0xffffffffu);
    CHECK(znx_radio_vm_reset(2, 0, 0, &act) == ZNX_RADIO_E_INVAL);
    CHECK(znx_radio_tick(0, 0, &act) == ZNX_RADIO_E_INVAL);

    /* Init once. A second init is refused and the first VM stays. */
    CHECK(znx_radio_init(1) == ZNX_RADIO_OK);
    CHECK(znx_radio_init(1) == ZNX_RADIO_E_INVAL);
    CHECK(znx_radio_init(9) == ZNX_RADIO_E_INVAL);
    CHECK(znx_radio_flags(&flags) == ZNX_RADIO_OK && flags == 1u);

    /* Ownership. */
    CHECK(znx_radio_claim(0, 1, 1, &app, &fresh) == ZNX_RADIO_OK);
    CHECK(fresh == 1 && app.slot == 0 && app.generation == 1 && app.takeover == 1 &&
          app.sequence != 0);
    CHECK(znx_radio_claim(1, 1, 1, &tmp, &fresh) == ZNX_RADIO_E_BUSY);
    CHECK(znx_radio_claim(2, 1, 0, &tmp, &fresh) == ZNX_RADIO_E_BUSY);
    CHECK(znx_radio_claim(0, 1, 0, &again, &fresh) == ZNX_RADIO_OK);
    CHECK(fresh == 0 && again.sequence == app.sequence && again.takeover == 1);
    CHECK(znx_radio_holder(&tmp) == 1 && tmp.sequence == app.sequence);

    /* Stale and foreign grants are refused and change nothing. */
    znx_radio_grant_t weaker = app;
    weaker.takeover = 0;
    CHECK(znx_radio_check_live(&weaker) == ZNX_RADIO_E_PERM);
    znx_radio_grant_t bogus = app;
    bogus.sequence = app.sequence + 7;
    CHECK(znx_radio_release(&bogus, 0, 0, &act) == ZNX_RADIO_E_PERM);
    znx_radio_grant_t intruder = app;
    intruder.slot = 1;
    CHECK(znx_radio_release(&intruder, 0, 0, &act) == ZNX_RADIO_E_PERM);
    /* Another owner's grant on a switch is BUSY, as claim.rs gives for a claim
     * by another instance. */
    CHECK(znx_radio_switch(&intruder, ZNX_RADIO_TARGET_STATION, 0, 1, 1, 0, 0, &act) ==
          ZNX_RADIO_E_BUSY);
    CHECK(znx_radio_holder(&tmp) == 1 && tmp.sequence == app.sequence);

    /* Target kind and driver-result validation. */
    CHECK(znx_radio_switch(&app, 9, 0, 1, 1, 0, 0, &act) == ZNX_RADIO_E_INVAL);
    CHECK(znx_radio_switch(&app, ZNX_RADIO_TARGET_STATION, 0, 0, 1, 0, 0, &act) ==
          ZNX_RADIO_E_INVAL);
    CHECK(znx_radio_switch(&app, ZNX_RADIO_TARGET_STATION, 0, 1, 0, 0, 0, &act) ==
          ZNX_RADIO_E_NOMEM);

    /* A protected hotspot, driven to the end. */
    CHECK(znx_radio_switch(&app, ZNX_RADIO_TARGET_HOTSPOT, 1, 1, 1, 0, 0, &act) == ZNX_RADIO_OK);
    CHECK(znx_radio_flags(&flags) == ZNX_RADIO_OK && flags == 0u); /* switch running */
    CHECK(znx_radio_switch(&app, ZNX_RADIO_TARGET_OFF, 0, 1, 1, 0, 0, &act) == ZNX_RADIO_E_BUSY);
    CHECK(drive(&act, 0, 0));
    CHECK(znx_radio_take_report(&rep) == 1);
    CHECK(rep.outcome == ZNX_RADIO_OUT_READY && rep.mode == ZN_LINK_MODE_HOTSPOT);
    CHECK(znx_radio_take_report(&rep) == 0);
    CHECK(znx_radio_flags(&flags) == ZNX_RADIO_OK && flags == 1u);

    zn_link_snapshot_t snap;
    memset(&snap, 0, sizeof snap);
    CHECK(znx_radio_fill_link(&snap) == ZNX_RADIO_OK);
    CHECK(snap.mode == ZN_LINK_MODE_HOTSPOT);

    /* Driver-state validation: nothing is applied for a bad value. */
    CHECK(znx_radio_sync(5, 5, 7, 0, 0) == ZNX_RADIO_E_INVAL);
    CHECK(znx_radio_sync(5, 5, ZN_LINK_MODE_OFF, 6, 0) == ZNX_RADIO_E_INVAL);
    CHECK(znx_radio_sync(5, 5, ZN_LINK_MODE_OFF, 0, 10) == ZNX_RADIO_E_INVAL);
    CHECK(znx_radio_fill_link(&snap) == ZNX_RADIO_OK && snap.mode == ZN_LINK_MODE_HOTSPOT);

    /* Failure causes must be 1..SHUTDOWN. */
    znx_radio_event_t bad;
    memset(&bad, 0, sizeof bad);
    bad.kind = ZNX_RADIO_EV_AP_FAILED;
    bad.epoch = 1;
    bad.cause = 0;
    CHECK(znx_radio_event(&bad, 0, 0, &act) == ZNX_RADIO_E_INVAL);
    bad.cause = 10;
    CHECK(znx_radio_event(&bad, 0, 0, &act) == ZNX_RADIO_E_INVAL);
    bad.kind = ZNX_RADIO_EV_STATION_FAILED;
    bad.cause = 0;
    CHECK(znx_radio_event(&bad, 0, 0, &act) == ZNX_RADIO_E_INVAL);
    CHECK(znx_radio_force_stop(0, 0, 0, &act) == ZNX_RADIO_E_INVAL);
    CHECK(znx_radio_force_stop(10, 0, 0, &act) == ZNX_RADIO_E_INVAL);

    /* Configuration gates. */
    CHECK(znx_radio_configure_check(&app, 1, ZNX_RADIO_PROBE_TRAFFIC) == ZNX_RADIO_OK);
    CHECK(znx_radio_configure_commit(&app, 0, ZNX_RADIO_PROBE_TRIAL) == ZNX_RADIO_E_BUSY);
    CHECK(znx_radio_configure_commit(&app, 0, 0) == ZNX_RADIO_OK);

    /* Release by the live holder returns to off; the claim is gone. */
    CHECK(znx_radio_release(&app, 0, 0, &act) == ZNX_RADIO_OK);
    CHECK(drive(&act, 0, 0));
    CHECK(znx_radio_holder(&tmp) == 0);
    CHECK(znx_radio_check_live(&app) == ZNX_RADIO_E_PERM);
    CHECK(znx_radio_take_report(&rep) == 1 && rep.outcome == ZNX_RADIO_OUT_READY);
    CHECK(znx_radio_fill_link(&snap) == ZNX_RADIO_OK && snap.mode == ZN_LINK_MODE_OFF);

    /* Regression (review blocker): a second init must not revive the released
     * grant. The next claim gets a larger sequence and the old grant stays stale. */
    CHECK(znx_radio_init(1) == ZNX_RADIO_E_INVAL);
    CHECK(znx_radio_claim(0, 1, 1, &again, &fresh) == ZNX_RADIO_OK && fresh == 1);
    CHECK(again.sequence > app.sequence);
    CHECK(znx_radio_check_live(&app) == ZNX_RADIO_E_PERM);
    CHECK(znx_radio_release(&app, 0, 0, &act) == ZNX_RADIO_E_PERM);
    CHECK(znx_radio_holder(&tmp) == 1 && tmp.sequence == again.sequence);
    CHECK(znx_radio_release(&again, 0, 0, &act) == ZNX_RADIO_OK);

    /* Instance lifecycle: a stop of another generation has no effect. */
    CHECK(znx_radio_claim(2, 5, 0, &g2, &fresh) == ZNX_RADIO_OK && fresh == 1);
    CHECK(znx_radio_owner_stopped(2, 4, 0, 0, &act) == ZNX_RADIO_OK);
    CHECK(act.kind == ZNX_RADIO_ACT_NONE);
    CHECK(znx_radio_check_live(&g2) == ZNX_RADIO_OK);
    CHECK(znx_radio_owner_stopped(2, 5, 0, 0, &act) == ZNX_RADIO_OK);
    CHECK(act.kind == ZNX_RADIO_ACT_NONE);
    CHECK(znx_radio_holder(&tmp) == 0);

    /* VM reset: needs a new epoch; drops the claim; old grants are stale. */
    CHECK(znx_radio_claim(3, 1, 1, &g2, &fresh) == ZNX_RADIO_OK);
    CHECK(znx_radio_vm_reset(1, 0, 0, &act) == ZNX_RADIO_E_INVAL); /* current epoch */
    CHECK(znx_radio_holder(&tmp) == 1);                          /* nothing changed */
    CHECK(znx_radio_vm_reset(2, 0, 0, &act) == ZNX_RADIO_OK);
    CHECK(act.kind == ZNX_RADIO_ACT_NONE);
    CHECK(znx_radio_holder(&tmp) == 0);
    CHECK(znx_radio_check_live(&g2) == ZNX_RADIO_E_PERM);

    if (failures) {
        fprintf(stderr, "%d failure(s)\n", failures);
        return 1;
    }
    printf("ok   radio C ABI smoke test (all checks)\n");
    return 0;
}
