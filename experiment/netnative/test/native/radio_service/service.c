/* N86: the production radio service adapter (firmware/runtime/znet_radio_service.c)
 * over the production radio rules (N84, the znx_radio_* FFI built with
 * zeniba_radio_ffi) and fake board ports.
 *
 * The rules are process-global and initialize once, so each scenario runs in
 * its own process: service <scenario>. run.sh runs every scenario.
 *
 * The fake driver records what the adapter asked of it (a trace of one letter
 * per action) and answers as a good driver would, unless a scenario scripts a
 * fault. Synthetic names and key material only. */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "radio_rules.h"
#include "znet_radio.h"
#include "znet_radio_admission.h"
#include "znet_radio_service.h"

static int failed;
#define CHECK(x)                                                                 \
    do {                                                                         \
        if (!(x)) {                                                              \
            failed++;                                                            \
            fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #x);                 \
        }                                                                        \
    } while (0)

/* ---- the fake board ---------------------------------------------------------- */

typedef struct {
    bool station, ap, protected_ap, dhcp;
    bool scan_busy;
    bool bad_cause;  /* the station start answers with a cause that does not exist */
    uint32_t live;   /* live transfers: the probe's traffic bit */
    bool saved;      /* a usable saved selection exists */
    uint32_t vm_epoch;
    uint32_t now;
    uint32_t caller;
    int depth, lock_calls, nested_locks;
    /* scripted faults */
    int ap_fault;       /* 0 ok, 1 start fails, 2 protected asked but up open */
    int station_fault;  /* 0 ok, 1 join fails */
    bool stop_stuck;    /* stops report the interface still up */
    bool wrong_answer;  /* a station start answers with another action's kind */
    bool hold[16];      /* poll withholds the result of this action kind */
    /* what the driver saw */
    char trace[256];
    unsigned tlen;
    uint8_t kind_run;
    znx_radio_event_t pend;
    uint32_t epoch_seen;
    const znr_target_t *target_seen;
    uint8_t key_seen[ZNR_KEY_MAX + 1u];
    unsigned key_len_seen;
    uint32_t reboots;
    bool saved_join;     /* the last station start joined the saved selection */
    uint8_t ssid_seen[ZNR_SSID_MAX];  /* the SSID the last start action received */
    unsigned ssid_len_seen;
    int config_calls;
    int config_fault;
    /* the adapter's publishes */
    int publishes;
    zn_status_t last_error;
    zn_status_t error_log[64];
    zn_link_snapshot_t last;
    /* re-entry */
    int reenter;
    int reenter_rc;
    const znr_service_t *svc;
} fake_t;

static fake_t F;

static void trace(char c) {
    if (F.tlen + 1u < sizeof F.trace) {
        F.trace[F.tlen++] = c;
        F.trace[F.tlen] = 0;
    }
}

static void p_lock(void *ctx) {
    (void)ctx;
    if (F.depth != 0) {
        F.nested_locks++;
    }
    F.depth++;
    F.lock_calls++;
}

static void p_unlock(void *ctx) {
    (void)ctx;
    F.depth--;
}

static uint32_t p_caller(void *ctx) {
    (void)ctx;
    return F.caller;
}

static uint32_t p_now(void *ctx) {
    (void)ctx;
    return F.now;
}

static uint32_t p_probe(void *ctx) {
    (void)ctx;
    uint32_t bits = 0;
    if (F.live != 0) bits |= ZNX_RADIO_PROBE_TRAFFIC;
    if (F.scan_busy) bits |= ZNX_RADIO_PROBE_SCAN_BUSY;
    if (F.saved) bits |= ZNX_RADIO_PROBE_SAVED;
    return bits;
}

static uint32_t p_vm_epoch(void *ctx) {
    (void)ctx;
    return F.vm_epoch;
}

static int p_check_target(void *ctx, const znr_target_t *t) {
    (void)ctx;
    if (t->kind == ZNR_TARGET_OFF) return 1;
    return t->ssid_len > 0;
}

static int p_reserve(void *ctx, const znr_target_t *t) {
    (void)ctx;
    (void)t;
    return 1;
}

static void record_ssid(const znr_target_t *t) {
    F.ssid_len_seen = (t != NULL && t->has_ssid) ? t->ssid_len : 0;
    if (F.ssid_len_seen != 0) memcpy(F.ssid_seen, t->ssid, F.ssid_len_seen);
}

static void p_run(void *ctx, uint8_t kind, uint32_t epoch, uint8_t protected_ap,
    const znr_target_t *t) {
    (void)ctx;
    F.kind_run = kind;
    memset(&F.pend, 0, sizeof F.pend);
    F.pend.epoch = epoch;
    switch (kind) {
    case ZNX_RADIO_ACT_RESET_SCAN:
        trace('s');
        break;
    case ZNX_RADIO_ACT_RETIRE:
        trace('R');
        F.live = 0;
        F.pend.kind = ZNX_RADIO_EV_RETIRED;
        break;
    case ZNX_RADIO_ACT_STOP_STATION:
        trace('x');
        F.station = false;
        F.pend.kind = ZNX_RADIO_EV_STOPPED;
        F.pend.flag = (!F.stop_stuck && !F.station) ? 1 : 0;
        break;
    case ZNX_RADIO_ACT_STOP_AP:
        trace('y');
        F.ap = false;
        F.protected_ap = false;
        F.dhcp = false;
        F.pend.kind = ZNX_RADIO_EV_STOPPED;
        F.pend.flag = (!F.stop_stuck && !F.ap) ? 1 : 0;
        break;
    case ZNX_RADIO_ACT_CLEAR:
        trace('c');
        F.epoch_seen = epoch;
        F.pend.kind = ZNX_RADIO_EV_CLEARED;
        F.pend.station = F.station;
        F.pend.ap = F.ap;
        F.pend.torn_address = (F.station || F.ap) ? 1 : 0;
        F.pend.torn_route = F.pend.torn_address;
        F.pend.torn_dns = F.pend.torn_address;
        break;
    case ZNX_RADIO_ACT_START_STATION:
        trace('S');
        F.epoch_seen = epoch;
        F.target_seen = t;
        F.saved_join = (t != NULL && t->kind == ZNR_TARGET_STATION && !t->has_ssid);
        record_ssid(t);
        if (F.wrong_answer) {
            F.pend.kind = ZNX_RADIO_EV_SCAN_IDLE;
        } else if (F.bad_cause) {
            F.pend.kind = ZNX_RADIO_EV_STATION_FAILED;
            F.pend.cause = 200;
        } else if (F.station_fault) {
            F.pend.kind = ZNX_RADIO_EV_STATION_FAILED;
            F.pend.cause = ZN_LINK_CAUSE_AUTH;
        } else {
            F.station = true;
            F.pend.kind = ZNX_RADIO_EV_STATION_UP;
            F.pend.station = 1;
        }
        break;
    case ZNX_RADIO_ACT_START_AP:
        trace(protected_ap ? 'P' : 'O');
        F.epoch_seen = epoch;
        F.target_seen = t;
        F.key_len_seen = t->has_key ? t->key_len : 0;
        if (t->has_key) memcpy(F.key_seen, t->key, t->key_len);
        record_ssid(t);
        if (F.ap_fault == 1) {
            F.pend.kind = ZNX_RADIO_EV_AP_FAILED;
            F.pend.cause = ZN_LINK_CAUSE_DRIVER;
        } else {
            F.ap = true;
            F.protected_ap = protected_ap && F.ap_fault != 2;
            F.dhcp = true;
            F.pend.kind = ZNX_RADIO_EV_AP_UP;
            F.pend.ap = 1;
            F.pend.protected = F.protected_ap;
            F.pend.dhcp_ap_only = 1;
            F.pend.dhcp_status = 0;
        }
        break;
    default:
        trace('?');
        break;
    }
    if (F.reenter) {
        /* A port callback calls back into the service on the same core. */
        znr_grant_t g = {0, 0, 0, 0};
        int fresh = 0;
        F.reenter_rc = F.svc->claim(NULL, 3, 9, 0, &g, &fresh);
    }
}

static int p_poll(void *ctx, uint8_t kind, znx_radio_event_t *ev) {
    (void)ctx;
    if (F.hold[kind]) return 0;
    if (kind == ZNX_RADIO_ACT_RESET_SCAN) {
        if (F.scan_busy) return 0;
        memset(ev, 0, sizeof *ev);
        ev->kind = ZNX_RADIO_EV_SCAN_IDLE;
        return 1;
    }
    if (F.kind_run != kind) {
        return 0; /* nothing started for this kind: the adapter must not ask */
    }
    *ev = F.pend;
    return 1;
}

static void p_fill(void *ctx, zn_link_snapshot_t *s) {
    (void)ctx;
    if (F.ap) {
        s->valid |= ZN_LINK_HAS_ADDRESS;
        s->address[0] = 192; s->address[1] = 168; s->address[2] = 4; s->address[3] = 1;
        s->netmask[0] = 255; s->netmask[1] = 255; s->netmask[2] = 255; s->netmask[3] = 0;
    }
}

static void p_publish(void *ctx, const zn_link_snapshot_t *s, zn_status_t error) {
    (void)ctx;
    F.publishes++;
    F.last = *s;
    F.last_error = error;
    if (F.publishes <= 64) {
        F.error_log[F.publishes - 1] = error;
    }
}

static void p_reboot(void *ctx) {
    (void)ctx;
    F.reboots++;
}

static int p_configure(void *ctx, const znr_config_t *c) {
    (void)ctx;
    (void)c;
    F.config_calls++;
    return F.config_fault ? ZNR_E_INVAL : ZNR_OK;
}

static int p_clients(void *ctx, uint8_t macs[][6], uint32_t cap) {
    (void)ctx;
    if (!F.ap || cap == 0) return 0;
    memset(macs[0], 0x02, 6);
    return 1;
}

static void p_capabilities(void *ctx, znr_caps_t *out) {
    (void)ctx;
    memset(out, 0, sizeof *out);
    out->flags = ZNR_CAP_STATION | ZNR_CAP_HOTSPOT_OPEN | ZNR_CAP_HOTSPOT_PROTECTED;
    out->max_clients = 4;
}

static znr_radio_ports_t ports(void) {
    znr_radio_ports_t p = {
        .ctx = NULL,
        .lock = p_lock,
        .unlock = p_unlock,
        .caller = p_caller,
        .now = p_now,
        .probe = p_probe,
        .vm_epoch = p_vm_epoch,
        .check_target = p_check_target,
        .reserve = p_reserve,
        .run = p_run,
        .poll = p_poll,
        .fill = p_fill,
        .publish = p_publish,
        .reboot = p_reboot,
        .configure = p_configure,
        .clients = p_clients,
        .capabilities = p_capabilities,
    };
    return p;
}

/* ---- helpers --------------------------------------------------------------------- */

static const znr_service_t *svc(void) {
    return znr_radio_service_table();
}

static void start(void) {
    memset(&F, 0, sizeof F);
    F.vm_epoch = 100;
    F.now = 1000;
    F.caller = 0;
    F.svc = NULL;
    znr_radio_ports_t p = ports();
    CHECK(znr_radio_service_init(&p) == ZNR_OK);
    F.svc = svc();
}

static void step_n(unsigned n, uint32_t advance_ms) {
    for (unsigned i = 0; i < n; ++i) {
        F.now += advance_ms;
        znr_radio_service_step();
    }
}

static void target_station(znr_target_t *t, const char *ssid) {
    memset(t, 0, sizeof *t);
    t->kind = ZNR_TARGET_STATION;
    t->has_ssid = 1;
    t->ssid_len = (uint8_t)strlen(ssid);
    memcpy(t->ssid, ssid, t->ssid_len);
}

static void target_hotspot(znr_target_t *t, const char *ssid, const char *key) {
    memset(t, 0, sizeof *t);
    t->kind = ZNR_TARGET_HOTSPOT;
    t->has_ssid = 1;
    t->ssid_len = (uint8_t)strlen(ssid);
    memcpy(t->ssid, ssid, t->ssid_len);
    if (key != NULL) {
        t->has_key = 1;
        t->key_len = (uint8_t)strlen(key);
        memcpy(t->key, key, t->key_len);
    }
    t->channel = 6;
}

static bool all_zero(const void *p, size_t n) {
    const unsigned char *c = p;
    for (size_t i = 0; i < n; ++i) {
        if (c[i] != 0) return false;
    }
    return true;
}

static void expect_mode(uint8_t mode, uint8_t phase) {
    CHECK(F.last.mode == mode);
    CHECK(F.last.phase == phase);
}

static void expect_quiet_radio(void) {
    CHECK(!F.station);
    CHECK(!F.ap);
    CHECK(!F.dhcp);
    CHECK(!F.protected_ap);
    CHECK(znr_radio_service_quiet());
}

static void claim_ok(uint8_t slot, uint32_t gen, int takeover, znr_grant_t *g) {
    int fresh = 0;
    CHECK(svc()->claim(NULL, slot, gen, takeover, g, &fresh) == ZNR_OK);
    CHECK(fresh == 1);
}

static void switch_ok(const znr_grant_t *g, const znr_target_t *t) {
    CHECK(svc()->switch_to(NULL, g, t) == ZNR_OK);
}

static int finish(const char *name) {
    if (failed == 0) {
        printf("ok   %s  trace=%s\n", name, F.trace);
        fflush(stdout);
    }
    return failed;
}

/* ---- scenarios ---------------------------------------------------------------------- */

static int s_init_once(void) {
    start();
    znr_radio_ports_t p = ports();
    CHECK(znr_radio_service_init(&p) == ZNR_E_INVAL);
    CHECK(svc() != NULL);
    znr_grant_t g;
    CHECK(svc()->holder(NULL, &g) == 0);
    expect_quiet_radio();
    CHECK(F.publishes >= 1); /* the initial snapshot */
    return finish("init_once");
}

static int s_open_hotspot(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t t;
    target_hotspot(&t, "zn-open", NULL);
    switch_ok(&g, &t);
    expect_mode(ZN_LINK_MODE_HOTSPOT, ZN_LINK_PHASE_UP);
    CHECK(F.ap && F.dhcp && !F.station);
    CHECK(!F.protected_ap);
    CHECK(F.last_error == ZN_STATUS_OK);
    CHECK(F.epoch_seen == F.last.interface_epoch);
    CHECK(F.key_len_seen == 0);
    return finish("open_hotspot");
}

static int s_protected_hotspot(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t t;
    target_hotspot(&t, "zn-secure", "correct-horse-1");
    switch_ok(&g, &t);
    expect_mode(ZN_LINK_MODE_HOTSPOT, ZN_LINK_PHASE_UP);
    CHECK(F.ap && F.protected_ap);
    CHECK(F.key_len_seen == 15);
    CHECK(memcmp(F.key_seen, "correct-horse-1", 15) == 0);
    /* The driver saw the key during the start; the adapter's copy is wiped. */
    CHECK(F.target_seen != NULL);
    CHECK(all_zero(F.target_seen, sizeof *F.target_seen));
    CHECK(F.last_error == ZN_STATUS_OK);
    return finish("protected_hotspot");
}

static int s_protected_never_open(void) {
    start();
    F.ap_fault = 2; /* the driver brings the access point up open */
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t t;
    target_hotspot(&t, "zn-secure", "correct-horse-1");
    switch_ok(&g, &t);
    /* A protected request never comes up open: the switch fails and ends offline. */
    CHECK(!F.ap && !F.protected_ap);
    CHECK(F.last.mode != ZN_LINK_MODE_HOTSPOT);
    CHECK(F.last_error == ZN_STATUS_IO);
    return finish("protected_never_open");
}

static int s_takeover_live_station(void) {
    start();
    znr_grant_t a, b;
    claim_ok(1, 7, 0, &a);
    znr_target_t st, ho;
    target_station(&st, "zn-saved");
    switch_ok(&a, &st);
    expect_mode(ZN_LINK_MODE_STATION, ZN_LINK_PHASE_UP);
    CHECK(F.station && !F.ap);

    F.live = 3; /* transfers run on the station */
    target_hotspot(&ho, "zn-hot", NULL);
    /* No takeover: a disruptive change is refused and changes nothing. */
    CHECK(svc()->switch_to(NULL, &a, &ho) == ZNR_E_BUSY);
    CHECK(F.station && !F.ap);
    expect_mode(ZN_LINK_MODE_STATION, ZN_LINK_PHASE_UP);

    /* A deliberate takeover: release, then claim with takeover. */
    CHECK(svc()->release(NULL, &a) == ZNR_OK);
    claim_ok(2, 8, 1, &b);
    CHECK(b.takeover == 1);
    switch_ok(&b, &ho);
    expect_mode(ZN_LINK_MODE_HOTSPOT, ZN_LINK_PHASE_UP);
    CHECK(!F.station && F.ap && F.dhcp);
    CHECK(F.live == 0); /* the retire ended the transfers */
    return finish("takeover_live_station");
}

static int s_failed_setup_rollback(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t st, ho;
    target_station(&st, "zn-saved");
    switch_ok(&g, &st);
    F.saved = true;
    F.ap_fault = 1; /* the access point does not start */
    target_hotspot(&ho, "zn-hot", "correct-horse-1");
    switch_ok(&g, &ho);
    /* Unwind: the start is stopped, the interface cleared, and the saved
     * selection is rejoined; the report says failed. */
    expect_mode(ZN_LINK_MODE_STATION, ZN_LINK_PHASE_UP);
    CHECK(F.station && !F.ap && !F.dhcp && !F.protected_ap);
    CHECK(F.last_error == ZN_STATUS_IO);
    CHECK(F.saved_join);
    return finish("failed_setup_rollback");
}

static int s_failed_setup_offline(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    F.ap_fault = 1;
    znr_target_t ho;
    target_hotspot(&ho, "zn-hot", "correct-horse-1");
    switch_ok(&g, &ho);
    /* No saved selection: the failed setup ends offline, never open. */
    expect_mode(ZN_LINK_MODE_OFF, ZN_LINK_PHASE_DOWN);
    expect_quiet_radio();
    CHECK(F.last_error == ZN_STATUS_IO);
    return finish("failed_setup_offline");
}

static int s_release_quiescence(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t ho;
    target_hotspot(&ho, "zn-hot", "correct-horse-1");
    switch_ok(&g, &ho);
    CHECK(F.ap);
    CHECK(svc()->release(NULL, &g) == ZNR_OK);
    expect_mode(ZN_LINK_MODE_OFF, ZN_LINK_PHASE_DOWN);
    expect_quiet_radio();
    /* A stale grant is refused after release. */
    CHECK(svc()->release(NULL, &g) == ZNR_E_PERM);
    /* The radio is free again for the next holder. */
    znr_grant_t h;
    claim_ok(2, 9, 0, &h);
    return finish("release_quiescence");
}

static int s_owner_stop_quiescence(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t st;
    target_station(&st, "zn-saved");
    switch_ok(&g, &st);
    CHECK(F.station);
    svc()->owner_stopped(NULL, 1, 7);
    expect_mode(ZN_LINK_MODE_OFF, ZN_LINK_PHASE_DOWN);
    expect_quiet_radio();
    CHECK(svc()->holder(NULL, &g) == 0);
    /* The stopped owner's grant is stale: its clients and switches are refused. */
    uint8_t macs[2][6];
    CHECK(svc()->clients(NULL, &g, macs, 2) == ZNR_E_PERM);
    return finish("owner_stop_quiescence");
}

static int s_vm_reset(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t ho;
    target_hotspot(&ho, "zn-hot", "correct-horse-1");
    switch_ok(&g, &ho);
    CHECK(F.ap);
    uint32_t before_publishes = (uint32_t)F.publishes;
    /* The same epoch is refused: nothing changes, the AP stays up. */
    F.vm_epoch = 100;
    svc()->reset(NULL);
    CHECK(F.ap && F.protected_ap);
    CHECK(F.publishes == (int)before_publishes);
    /* A new VM epoch drops the claim and stops the access point. */
    F.vm_epoch = 101;
    svc()->reset(NULL);
    expect_mode(ZN_LINK_MODE_OFF, ZN_LINK_PHASE_DOWN);
    expect_quiet_radio();
    uint8_t macs[2][6];
    CHECK(svc()->clients(NULL, &g, macs, 2) == ZNR_E_PERM);
    CHECK(svc()->release(NULL, &g) == ZNR_E_PERM);
    return finish("vm_reset");
}

static int s_busy_perm_pins(void) {
    start();
    znr_grant_t a, b, stale;
    claim_ok(1, 7, 0, &a);
    /* Another instance holds the claim: BUSY for a claim without takeover. */
    int fresh = 0;
    znr_grant_t other;
    CHECK(svc()->claim(NULL, 2, 8, 0, &other, &fresh) == ZNR_E_BUSY);
    CHECK(svc()->claim(NULL, 2, 8, 1, &other, &fresh) == ZNR_E_BUSY);
    /* The holder's repeat returns the live grant and ignores takeover. */
    CHECK(svc()->claim(NULL, 1, 7, 1, &b, &fresh) == ZNR_OK);
    CHECK(fresh == 0 && b.sequence == a.sequence && b.takeover == 0);

    /* A grant of another owner: release and clients are PERM, a switch is BUSY. */
    znr_grant_t intruder = {2, 0, 8, a.sequence};
    CHECK(svc()->release(NULL, &intruder) == ZNR_E_PERM);
    CHECK(svc()->clients(NULL, &intruder, NULL, 0) == ZNR_E_PERM);
    znr_target_t st;
    target_station(&st, "zn-saved");
    CHECK(svc()->switch_to(NULL, &intruder, &st) == ZNR_E_BUSY);

    /* A grant with the holder's slot but a wrong sequence is not live: PERM. */
    znr_grant_t wrong_seq = {1, 0, 7, a.sequence + 1u};
    CHECK(svc()->release(NULL, &wrong_seq) == ZNR_E_PERM);
    CHECK(svc()->switch_to(NULL, &wrong_seq, &st) == ZNR_E_PERM);

    /* A grant with a flipped takeover flag is not live either. */
    znr_grant_t flipped = a;
    flipped.takeover = 1;
    CHECK(svc()->release(NULL, &flipped) == ZNR_E_PERM);

    /* Invalid targets are refused by the rules, not the driver: INVAL. */
    znr_target_t bad;
    target_station(&bad, "zn-saved");
    bad.kind = 9;
    CHECK(svc()->switch_to(NULL, &a, &bad) == ZNR_E_INVAL);
    CHECK(F.trace[0] == 0); /* nothing ran */

    /* The live holder's switch with an empty SSID is refused by the adapter
     * check: INVAL, nothing changes. */
    znr_target_t empty;
    target_station(&empty, "x");
    empty.ssid_len = 0;
    CHECK(svc()->switch_to(NULL, &a, &empty) == ZNR_E_INVAL);

    /* Then the holder releases; the same grant is stale and PERM afterwards. */
    CHECK(svc()->release(NULL, &a) == ZNR_OK);
    CHECK(svc()->release(NULL, &a) == ZNR_E_PERM);
    CHECK(svc()->switch_to(NULL, &a, &st) == ZNR_E_PERM);
    CHECK(svc()->clients(NULL, &a, NULL, 0) == ZNR_E_PERM);
    stale = a;
    CHECK(svc()->holder(NULL, &stale) == 0);
    /* A claim after release is still fresh: the sequence is never reused. */
    znr_grant_t c;
    claim_ok(2, 8, 0, &c);
    CHECK(c.sequence != a.sequence);
    return finish("busy_perm_pins");
}

static int s_reentry_busy(void) {
    start();
    F.reenter = 1; /* the start action calls claim from inside the port */
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t ho;
    target_hotspot(&ho, "zn-hot", NULL);
    switch_ok(&g, &ho);
    CHECK(F.reenter_rc == ZNR_E_BUSY);
    CHECK(F.nested_locks == 0);
    expect_mode(ZN_LINK_MODE_HOTSPOT, ZN_LINK_PHASE_UP);
    CHECK(znr_radio_service_stats().busy >= 1);
    return finish("reentry_busy");
}

static int s_async_start(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t st;
    target_station(&st, "zn-saved");
    F.hold[ZNX_RADIO_ACT_START_STATION] = true;
    switch_ok(&g, &st);
    /* The join is pending: the switch waits, the snapshot shows starting. */
    CHECK(F.station);
    CHECK(F.last.phase == ZN_LINK_PHASE_STARTING);
    CHECK(!znr_radio_service_quiet());
    /* A second switch while the first waits is refused as BUSY. */
    znr_target_t ho;
    target_hotspot(&ho, "zn-hot", NULL);
    CHECK(svc()->switch_to(NULL, &g, &ho) == ZNR_E_BUSY);
    step_n(3, 10); /* still waiting */
    CHECK(F.last.phase == ZN_LINK_PHASE_STARTING);
    F.hold[ZNX_RADIO_ACT_START_STATION] = false;
    step_n(1, 10);
    expect_mode(ZN_LINK_MODE_STATION, ZN_LINK_PHASE_UP);
    CHECK(F.station);
    CHECK(znr_radio_service_stats().reports == 1); /* the wait finished the switch */
    uint32_t events = znr_radio_service_stats().events;
    step_n(2, 10); /* nothing awaited: no answer is fed again */
    CHECK(znr_radio_service_stats().events == events);
    return finish("async_start");
}

static int s_scan_drain_abort(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t st;
    target_station(&st, "zn-saved");
    switch_ok(&g, &st);
    expect_mode(ZN_LINK_MODE_STATION, ZN_LINK_PHASE_UP);
    F.scan_busy = true; /* a scan that never drains */
    znr_target_t ho;
    target_hotspot(&ho, "zn-hot", NULL);
    switch_ok(&g, &ho);
    CHECK(F.last.mode == ZN_LINK_MODE_STATION);
    /* The drain deadline aborts: the old mode resumes, nothing changed, and the
     * settled snapshot is published with a busy status. */
    step_n(1, 60000);
    CHECK(F.last.mode == ZN_LINK_MODE_STATION);
    CHECK(F.station && !F.ap);
    CHECK(F.last_error == ZN_STATUS_BUSY);
    CHECK(!F.ap);
    /* The aborted wait is over: a late scan answer is not fed to the rules. */
    uint32_t events = znr_radio_service_stats().events;
    F.scan_busy = false;
    step_n(2, 10);
    CHECK(znr_radio_service_stats().events == events);
    return finish("scan_drain_abort");
}

static int s_failed_cleanup_reboots(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t ho;
    target_hotspot(&ho, "zn-hot", NULL);
    switch_ok(&g, &ho);
    F.stop_stuck = true; /* the interface still reads up after a stop */
    CHECK(svc()->release(NULL, &g) == ZNR_OK);
    CHECK(F.reboots == 1);
    return finish("failed_cleanup_reboots");
}

static int s_driver_answer_mismatch(void) {
    start();
    F.wrong_answer = true; /* the station start answers with a scan result */
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t st;
    target_station(&st, "zn-saved");
    switch_ok(&g, &st);
    /* A start answered with the wrong kind is a failed start: no station, offline. */
    expect_mode(ZN_LINK_MODE_OFF, ZN_LINK_PHASE_DOWN);
    expect_quiet_radio();
    CHECK(F.last_error == ZN_STATUS_IO);
    return finish("driver_answer_mismatch");
}

static int s_configure_disruptive(void) {
    start();
    znr_grant_t a, b;
    claim_ok(1, 7, 0, &a);
    znr_target_t st;
    target_station(&st, "zn-saved");
    switch_ok(&a, &st);
    F.live = 2; /* transfers run on the station */
    znr_config_t country = {ZNR_CONFIG_COUNTRY, 0, {'D', 'E'}};
    znr_config_t power = {ZNR_CONFIG_POWER, ZNR_POWER_SAVE, {0, 0}};
    /* A country change interrupts traffic: refused without takeover, nothing applied. */
    CHECK(svc()->configure(NULL, &a, &country) == ZNR_E_BUSY);
    CHECK(F.config_calls == 0);
    /* A power change is not disruptive. */
    CHECK(svc()->configure(NULL, &a, &power) == ZNR_OK);
    CHECK(F.config_calls == 1);
    /* The driver refusing a change is reported, and the rules record nothing. */
    F.config_fault = 1;
    CHECK(svc()->configure(NULL, &a, &power) == ZNR_E_INVAL);
    F.config_fault = 0;
    /* With a takeover grant the country change may go on. */
    CHECK(svc()->release(NULL, &a) == ZNR_OK);
    F.live = 0;
    claim_ok(2, 8, 1, &b);
    F.live = 2;
    CHECK(svc()->configure(NULL, &b, &country) == ZNR_OK);
    CHECK(F.config_calls == 3);
    /* The former holder is another owner now: BUSY, as for a switch. */
    CHECK(svc()->configure(NULL, &a, &power) == ZNR_E_BUSY);
    /* The holder with a stale sequence is PERM, and the driver is not asked. */
    znr_grant_t stale_b = b;
    stale_b.sequence += 1u;
    CHECK(svc()->configure(NULL, &stale_b, &power) == ZNR_E_PERM);
    CHECK(F.config_calls == 3);
    return finish("configure_disruptive");
}

static int s_publish_dedupe(void) {
    start();
    int base = F.publishes;
    step_n(20, 10); /* idle: nothing changed */
    CHECK(F.publishes == base);
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    /* A refused call changes nothing and publishes nothing. */
    CHECK(svc()->release(NULL, &(znr_grant_t){5, 0, 5, 5}) == ZNR_E_PERM);
    CHECK(F.publishes == base);
    return finish("publish_dedupe");
}

static int s_async_key_wiped(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t ho;
    target_hotspot(&ho, "zn-secure", "correct-horse-1");
    F.hold[ZNX_RADIO_ACT_START_AP] = true;
    switch_ok(&g, &ho);
    /* While the protected start waits, the adapter keeps no copy of the key. */
    CHECK(F.key_len_seen == 15);
    CHECK(F.target_seen != NULL && all_zero(F.target_seen, sizeof *F.target_seen));
    F.hold[ZNX_RADIO_ACT_START_AP] = false;
    step_n(1, 10);
    expect_mode(ZN_LINK_MODE_HOTSPOT, ZN_LINK_PHASE_UP);
    CHECK(F.protected_ap);
    return finish("async_key_wiped");
}

/* A station switch whose stop waits while the loop goes idle: the requested
 * station must survive to its start, not be replaced by the saved selection. */
static int s_async_stop_station_target(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t st;
    target_station(&st, "zn-saved");
    switch_ok(&g, &st);
    CHECK(F.station);
    F.hold[ZNX_RADIO_ACT_STOP_STATION] = true;
    znr_target_t next;
    target_station(&next, "zn-new");
    switch_ok(&g, &next);
    step_n(2, 10); /* idle while the stop waits */
    F.hold[ZNX_RADIO_ACT_STOP_STATION] = false;
    step_n(1, 10);
    CHECK(!F.saved_join);
    CHECK(F.ssid_len_seen == 6 && memcmp(F.ssid_seen, "zn-new", 6) == 0);
    expect_mode(ZN_LINK_MODE_STATION, ZN_LINK_PHASE_UP);
    CHECK(F.station);
    return finish("async_stop_station_target");
}

/* A protected AP switch whose stop waits while the loop goes idle: the staged
 * SSID and exact key must reach the start action. */
static int s_async_stop_protected_key(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t st;
    target_station(&st, "zn-saved");
    switch_ok(&g, &st);
    F.hold[ZNX_RADIO_ACT_STOP_STATION] = true;
    znr_target_t ho;
    target_hotspot(&ho, "zn-secure", "correct-horse-1");
    switch_ok(&g, &ho);
    step_n(2, 10);
    F.hold[ZNX_RADIO_ACT_STOP_STATION] = false;
    step_n(1, 10);
    CHECK(F.ssid_len_seen == 9 && memcmp(F.ssid_seen, "zn-secure", 9) == 0);
    CHECK(F.key_len_seen == 15 && memcmp(F.key_seen, "correct-horse-1", 15) == 0);
    expect_mode(ZN_LINK_MODE_HOTSPOT, ZN_LINK_PHASE_UP);
    CHECK(F.protected_ap);
    return finish("async_stop_protected_key");
}

/* A second switch refused as BUSY must leave the first switch's staged target
 * untouched: the AP start that follows gets the first SSID and key. */
static int s_second_switch_keeps_target(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t st;
    target_station(&st, "zn-saved");
    switch_ok(&g, &st);
    F.hold[ZNX_RADIO_ACT_STOP_STATION] = true;
    znr_target_t first;
    target_hotspot(&first, "zn-first", "first-key-1234");
    switch_ok(&g, &first);
    znr_target_t second;
    target_station(&second, "zn-second");
    CHECK(svc()->switch_to(NULL, &g, &second) == ZNR_E_BUSY);
    step_n(2, 10);
    F.hold[ZNX_RADIO_ACT_STOP_STATION] = false;
    step_n(1, 10);
    CHECK(F.ssid_len_seen == 8 && memcmp(F.ssid_seen, "zn-first", 8) == 0);
    CHECK(F.key_len_seen == 14 && memcmp(F.key_seen, "first-key-1234", 14) == 0);
    expect_mode(ZN_LINK_MODE_HOTSPOT, ZN_LINK_PHASE_UP);
    CHECK(F.protected_ap);
    return finish("second_switch_keeps_target");
}

/* A switch to a hotspot waits on a held station stop. The rules then answer
 * the replacement (how) with ACT_NONE, which must keep the wait; a non-NONE
 * replacement must run. how: 0 owner stop, 1 release, 2 force stop, 3 VM
 * reset, -1 none (control). The held stop is released, idle steps and deadlines
 * pass, and the radio must end offline with no reboot, or hotspot for control. */
static int wait_then_replace(const char *name, int how) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t st;
    target_station(&st, "zn-saved");
    switch_ok(&g, &st);
    CHECK(F.station);
    F.hold[ZNX_RADIO_ACT_STOP_STATION] = true;
    znr_target_t ho;
    target_hotspot(&ho, "zn-hot", NULL);
    switch_ok(&g, &ho);
    CHECK(!znr_radio_service_quiet()); /* the switch waits on the stop */
    switch (how) {
    case 0:
        svc()->owner_stopped(NULL, 1, 7);
        break;
    case 1:
        CHECK(svc()->release(NULL, &g) == ZNR_OK);
        break;
    case 2:
        svc()->force_stop(NULL, ZN_LINK_CAUSE_REQUESTED);
        break;
    case 3:
        F.vm_epoch = 101;
        svc()->reset(NULL);
        break;
    default:
        break;
    }
    /* Idle steps, then the stop answers, then deadlines pass. */
    step_n(2, 10);
    F.hold[ZNX_RADIO_ACT_STOP_STATION] = false;
    step_n(1, 10);
    step_n(3, 20000);
    CHECK(F.reboots == 0);
    /* N91: however the wait ended, the transition gives its admission back. */
    CHECK(!znr_adm_radio_active());
    CHECK(znr_adm_settings_enter());
    znr_adm_settings_leave();
    if (how < 0) {
        expect_mode(ZN_LINK_MODE_HOTSPOT, ZN_LINK_PHASE_UP);
        CHECK(F.ap && !F.station);
    } else {
        expect_mode(ZN_LINK_MODE_OFF, ZN_LINK_PHASE_DOWN);
        expect_quiet_radio();
    }
    return finish(name);
}

static int s_stop_wait_control(void) {
    return wait_then_replace("stop_wait_control", -1);
}

static int s_owner_stop_keeps_wait(void) {
    return wait_then_replace("owner_stop_keeps_wait", 0);
}

static int s_release_keeps_wait(void) {
    return wait_then_replace("release_keeps_wait", 1);
}

static int s_force_stop_keeps_wait(void) {
    return wait_then_replace("force_stop_keeps_wait", 2);
}

static int s_reset_replaces_wait(void) {
    return wait_then_replace("reset_replaces_wait", 3);
}

/* ---- N91: station admission between the radio and Settings ------------------------ */

/* A Settings station call holds the station: every entry that can start driver
 * work is refused BUSY and changes nothing. A step with no switch open has nothing
 * to do, so it runs, takes no admission and starts nothing (CTF12). */
static int s_settings_holds_entries(void) {
    start();
    CHECK(znr_adm_settings_enter());
    znr_grant_t g;
    int fresh = 0;
    CHECK(svc()->claim(NULL, 1, 7, 0, &g, &fresh) == ZNR_E_BUSY);
    CHECK(fresh == 0);
    CHECK(F.tlen == 0);             /* no driver action ran */
    CHECK(!F.station && !F.ap);
    step_n(3, 10);                  /* idle steps: not refused, and no action */
    CHECK(F.tlen == 0);
    CHECK(!znr_adm_radio_active()); /* the radio holds nothing while Settings does */
    CHECK(znr_radio_service_stats().settings_refused == 1);
    znr_adm_settings_leave();
    /* Released: the same claim and switch run. */
    claim_ok(1, 7, 0, &g);
    znr_target_t st;
    target_station(&st, "zn-saved");
    switch_ok(&g, &st);
    expect_mode(ZN_LINK_MODE_STATION, ZN_LINK_PHASE_UP);
    CHECK(!znr_adm_radio_active());
    return finish("settings_holds_entries");
}

/* An idle step takes no admission, so no Settings call can meet it (CTF12). A step
 * with a switch open does: here the drain wait, whose deadline must still pass. */
static int s_idle_step_takes_no_admission(void) {
    start();
    uint32_t before = znr_adm_stats().radio_admitted;
    step_n(50, 1000);
    CHECK(znr_adm_stats().radio_admitted == before);
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t st;
    target_station(&st, "zn-saved");
    switch_ok(&g, &st);
    before = znr_adm_stats().radio_admitted;
    step_n(50, 1000);
    CHECK(znr_adm_stats().radio_admitted == before);
    F.scan_busy = true;
    znr_target_t ho;
    target_hotspot(&ho, "zn-hot", NULL);
    switch_ok(&g, &ho);
    CHECK(!znr_radio_service_quiet() && znr_adm_radio_active());
    step_n(1, 60000);
    CHECK(!znr_adm_radio_active());
    F.scan_busy = false;
    return finish("idle_step_takes_no_admission");
}

/* A switch that waits for the driver holds the station: a Settings station call is
 * refused until the report, then it runs. */
static int s_radio_transition_refuses_settings(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t st;
    target_station(&st, "zn-saved");
    F.hold[ZNX_RADIO_ACT_START_STATION] = true;
    switch_ok(&g, &st);
    CHECK(!znr_radio_service_quiet());
    CHECK(znr_adm_radio_active());
    CHECK(!znr_adm_settings_enter());  /* refused while the radio transitions */
    CHECK(znr_adm_settings_count() == 0);
    step_n(2, 10);
    CHECK(znr_adm_radio_active());     /* still waiting, still held */
    CHECK(!znr_adm_settings_enter());
    F.hold[ZNX_RADIO_ACT_START_STATION] = false;
    step_n(1, 10);
    expect_mode(ZN_LINK_MODE_STATION, ZN_LINK_PHASE_UP);
    CHECK(!znr_adm_radio_active());    /* the report ended the transition */
    CHECK(znr_adm_settings_enter());
    znr_adm_settings_leave();
    return finish("radio_transition_refuses_settings");
}

/* A switch that finishes at once ends its admission with the call. */
static int s_sync_switch_releases(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t ho;
    target_hotspot(&ho, "zn-hot", NULL);
    switch_ok(&g, &ho);
    expect_mode(ZN_LINK_MODE_HOTSPOT, ZN_LINK_PHASE_UP);
    CHECK(!znr_adm_radio_active());
    CHECK(znr_adm_settings_enter());
    znr_adm_settings_leave();
    return finish("sync_switch_releases");
}

/* N91: a switch that waits with no driver action in flight (a scan drain) is an
 * open transition: it holds admission until its deadline reports. */
static int s_drain_wait_holds_admission(void) {
    start();
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t st;
    target_station(&st, "zn-saved");
    switch_ok(&g, &st);
    expect_mode(ZN_LINK_MODE_STATION, ZN_LINK_PHASE_UP);
    F.scan_busy = true;
    znr_target_t ho;
    target_hotspot(&ho, "zn-hot", NULL);
    switch_ok(&g, &ho);
    CHECK(!znr_radio_service_quiet());
    CHECK(znr_adm_radio_active());        /* open, though no action waits */
    CHECK(!znr_adm_settings_enter());
    step_n(1, 60000);                     /* the drain deadline reports the abort */
    CHECK(!znr_adm_radio_active());
    CHECK(znr_adm_settings_enter());
    znr_adm_settings_leave();
    F.scan_busy = false;
    return finish("drain_wait_holds_admission");
}

/* The rules reject an answer of the driver, so no action waits and none follows. A
 * release opened this switch, not a request. The steps must still go on, or its
 * deadline never comes (CTF12). */
static int s_rejected_answer_keeps_ticking(void) {
    start();
    F.saved = true;
    znr_grant_t g;
    claim_ok(1, 7, 0, &g);
    znr_target_t ho;
    target_hotspot(&ho, "zn-hot", NULL);
    switch_ok(&g, &ho);
    expect_mode(ZN_LINK_MODE_HOTSPOT, ZN_LINK_PHASE_UP);
    F.bad_cause = true;
    CHECK(svc()->release(NULL, &g) == ZNR_OK);
    CHECK(znr_radio_service_stats().rejected == 1);
    CHECK(F.last.phase == ZN_LINK_PHASE_STARTING);
    CHECK(znr_adm_radio_active());
    step_n(3, 60000);
    expect_mode(ZN_LINK_MODE_OFF, ZN_LINK_PHASE_DOWN);
    CHECK(!znr_adm_radio_active());
    CHECK(F.reboots == 0);
    return finish("rejected_answer_keeps_ticking");
}

typedef int (*scenario_fn)(void);
static const struct {
    const char *name;
    scenario_fn fn;
} scenarios[] = {
    {"init_once", s_init_once},
    {"open_hotspot", s_open_hotspot},
    {"protected_hotspot", s_protected_hotspot},
    {"protected_never_open", s_protected_never_open},
    {"takeover_live_station", s_takeover_live_station},
    {"failed_setup_rollback", s_failed_setup_rollback},
    {"failed_setup_offline", s_failed_setup_offline},
    {"release_quiescence", s_release_quiescence},
    {"owner_stop_quiescence", s_owner_stop_quiescence},
    {"vm_reset", s_vm_reset},
    {"busy_perm_pins", s_busy_perm_pins},
    {"reentry_busy", s_reentry_busy},
    {"async_start", s_async_start},
    {"scan_drain_abort", s_scan_drain_abort},
    {"failed_cleanup_reboots", s_failed_cleanup_reboots},
    {"driver_answer_mismatch", s_driver_answer_mismatch},
    {"configure_disruptive", s_configure_disruptive},
    {"async_key_wiped", s_async_key_wiped},
    {"stop_wait_control", s_stop_wait_control},
    {"owner_stop_keeps_wait", s_owner_stop_keeps_wait},
    {"release_keeps_wait", s_release_keeps_wait},
    {"force_stop_keeps_wait", s_force_stop_keeps_wait},
    {"reset_replaces_wait", s_reset_replaces_wait},
    {"async_stop_station_target", s_async_stop_station_target},
    {"async_stop_protected_key", s_async_stop_protected_key},
    {"second_switch_keeps_target", s_second_switch_keeps_target},
    {"publish_dedupe", s_publish_dedupe},
    {"settings_holds_entries", s_settings_holds_entries},
    {"idle_step_takes_no_admission", s_idle_step_takes_no_admission},
    {"radio_transition_refuses_settings", s_radio_transition_refuses_settings},
    {"sync_switch_releases", s_sync_switch_releases},
    {"drain_wait_holds_admission", s_drain_wait_holds_admission},
    {"rejected_answer_keeps_ticking", s_rejected_answer_keeps_ticking},
};

int main(int argc, char **argv) {
    if (argc != 2) {
        fprintf(stderr, "usage: service <scenario>\n");
        return 2;
    }
    for (size_t i = 0; i < sizeof scenarios / sizeof scenarios[0]; ++i) {
        if (strcmp(argv[1], scenarios[i].name) == 0) {
            int rc = scenarios[i].fn();
            if (rc != 0) {
                fprintf(stderr, "FAIL scenario %s\n", argv[1]);
                return 1;
            }
            return 0;
        }
    }
    fprintf(stderr, "unknown scenario %s\n", argv[1]);
    return 2;
}
