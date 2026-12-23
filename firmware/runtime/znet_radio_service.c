// SPDX-License-Identifier: Apache-2.0
//
// The production radio service adapter (plan row N86). See znet_radio_service.h.
//
// Shape of one entry. Every entry takes the lock, calls one N84 rule, and if
// the rule returns an action runs carry(): it carries out the action, waits
// for the driver if the action is asynchronous, feeds the result back as an
// event, and repeats with the next action. The rules keep the state; this
// file only moves results between them and the board.

#include <string.h>

#include "../net/radio_rules.h"
#include "znet_radio.h"
#include "znet_radio_admission.h"
#include "znet_radio_service.h"

// A switch runs a few actions in a row (at most nine kinds, once each in a
// normal path). A longer chain means the rules and the driver disagree, and
// the radio is reset through the recovery path.
#define R_MAX_ACTIONS 32u

// The publishing dedupe ignores rssi, as the binding does.
static struct {
    bool init;
    volatile bool in_call;
    uint32_t owner;      // the core inside the current entry
    bool waiting;        // an asynchronous action waits for poll
    // The rules have a switch that they have not yet reported: set by an accepted
    // request and by every action. With waiting, it is the radio transition that
    // holds station admission (N91).
    bool switch_open;
    uint8_t pending;     // ZNX_RADIO_ACT_* of the waiting action
    uint32_t pending_epoch;
    znr_radio_ports_t ports;
    znr_target_t target; // the switch target: wiped after its start action
    zn_link_snapshot_t last;
    bool published;
    znr_radio_stats_t stats;
} R;

// ---- entry, serialization and secrets -----------------------------------------

// transition: the entry can start driver work, so it takes station admission
// (N91) under the lock. A refused entry changes nothing and returns BUSY.
static int enter(bool transition) {
    uint32_t me = R.ports.caller(R.ports.ctx);
    if (R.in_call && R.owner == me) {
        R.stats.busy++;
        return ZNR_E_BUSY;
    }
    R.ports.lock(R.ports.ctx);
    if (transition && !znr_adm_radio_begin()) {
        R.stats.settings_refused++;
        R.ports.unlock(R.ports.ctx);
        return ZNR_E_BUSY;
    }
    R.in_call = true;
    R.owner = me;
    R.stats.entries++;
    return ZNR_OK;
}

// Admission ends with the transition: no driver action waits and no switch is
// open. Until then it stays with the radio, so a Settings station call is refused.
static bool transition_active(void) {
    #if ZNR_HOTSPOT_ONLY
    // The access point has the interface too, for as long as it is up.
    if (R.published && R.last.mode == ZN_LINK_MODE_HOTSPOT) {
        return true;
    }
    #endif
    return R.waiting || R.switch_open;
}

static void leave(void) {
    R.in_call = false;
    if (!transition_active()) {
        znr_adm_radio_end();
    }
    R.ports.unlock(R.ports.ctx);
}

static void wipe_target(void) {
    volatile uint8_t *p = (volatile uint8_t *)&R.target;
    for (size_t i = 0; i < sizeof R.target; ++i) {
        p[i] = 0;
    }
}

static uint32_t now(void) {
    return R.ports.now(R.ports.ctx);
}

static uint32_t probe(void) {
    return R.ports.probe(R.ports.ctx);
}

static void to_rules(const znr_grant_t *g, znx_radio_grant_t *out) {
    out->slot = g->slot;
    out->takeover = g->takeover;
    out->generation = g->generation;
    out->sequence = g->sequence;
}

static void from_rules(const znx_radio_grant_t *g, znr_grant_t *out) {
    out->slot = g->slot;
    out->takeover = g->takeover;
    out->generation = g->generation;
    out->sequence = g->sequence;
}

// ---- publishing ----------------------------------------------------------------

// Writes the driver fields, then the rules' own fields, and publishes when
// something changed. A forced publish is the settled snapshot of a switch.
static void publish_now(zn_status_t error, bool force) {
    zn_link_snapshot_t s;
    memset(&s, 0, sizeof s);
    R.ports.fill(R.ports.ctx, &s);
    if (znx_radio_fill_link(&s) != ZNX_RADIO_OK) {
        return; // not initialized: nothing to publish
    }
    zn_link_snapshot_t a = s, b = R.last;
    a.rssi = 0;
    b.rssi = 0;
    if (!force && error == ZN_STATUS_OK && R.published && memcmp(&a, &b, sizeof a) == 0) {
        return;
    }
    R.last = s;
    R.published = true;
    R.stats.publishes++;
    R.ports.publish(R.ports.ctx, &s, error);
}

// The settled snapshot of a finished switch, once. Nothing is published for a
// step that did not finish a switch.
static void finish_switch(void) {
    znx_radio_report_t rep;
    if (znx_radio_take_report(&rep) != 1) {
        // Still switching (an asynchronous stop or start waits): the staged
        // target stays until its start action or the report.
        publish_now(ZN_STATUS_OK, false);
        return;
    }
    // A report exists only once the rules have finished the switch: nothing
    // is awaited any more, and nothing of it needs keeping.
    R.waiting = false;
    R.switch_open = false;
    wipe_target();
    R.stats.reports++;
    zn_status_t st = ZN_STATUS_OK;
    switch (rep.outcome) {
    case ZNX_RADIO_OUT_FAILED:
        st = ZN_STATUS_IO;
        break;
    case ZNX_RADIO_OUT_ABORTED:
        // Lost authority ends stale; a stalled scan or a busy switch is busy.
        st = rep.detail == ZNX_RADIO_ABORT_AUTHORITY ? ZN_STATUS_STALE : ZN_STATUS_BUSY;
        break;
    default:
        break;
    }
    publish_now(st, true);
}

// ---- driver actions ------------------------------------------------------------

static bool is_start(uint8_t kind) {
    return kind == ZNX_RADIO_ACT_START_STATION || kind == ZNX_RADIO_ACT_START_AP;
}

// Makes the driver's answer fit the action it answers. A mismatched answer is
// a driver fault: a failed start, a failed stop, or a clear that shows the
// interface up, which the rules turn into a reboot. Scan idle and retirement
// are not failures; a mismatch there keeps waiting for the deadline.
static bool normalize(znx_radio_event_t *ev) {
    switch (R.pending) {
    case ZNX_RADIO_ACT_RESET_SCAN:
        return ev->kind == ZNX_RADIO_EV_SCAN_IDLE;
    case ZNX_RADIO_ACT_RETIRE:
        return ev->kind == ZNX_RADIO_EV_RETIRED;
    case ZNX_RADIO_ACT_STOP_STATION:
    case ZNX_RADIO_ACT_STOP_AP:
        if (ev->kind != ZNX_RADIO_EV_STOPPED) {
            memset(ev, 0, sizeof *ev);
            ev->kind = ZNX_RADIO_EV_STOPPED;
            ev->flag = 0;
        }
        return true;
    case ZNX_RADIO_ACT_CLEAR:
        if (ev->kind != ZNX_RADIO_EV_CLEARED) {
            memset(ev, 0, sizeof *ev);
            ev->kind = ZNX_RADIO_EV_CLEARED;
            ev->station = 1;
            ev->ap = 1;
        }
        return true;
    case ZNX_RADIO_ACT_START_STATION:
        if (ev->kind != ZNX_RADIO_EV_STATION_UP && ev->kind != ZNX_RADIO_EV_STATION_FAILED) {
            memset(ev, 0, sizeof *ev);
            ev->kind = ZNX_RADIO_EV_STATION_FAILED;
            ev->cause = ZN_LINK_CAUSE_DRIVER;
        }
        ev->epoch = R.pending_epoch;
        return true;
    case ZNX_RADIO_ACT_START_AP:
        if (ev->kind != ZNX_RADIO_EV_AP_UP && ev->kind != ZNX_RADIO_EV_AP_FAILED) {
            memset(ev, 0, sizeof *ev);
            ev->kind = ZNX_RADIO_EV_AP_FAILED;
            ev->cause = ZN_LINK_CAUSE_DRIVER;
        }
        ev->epoch = R.pending_epoch;
        return true;
    default:
        return false;
    }
}

// Feeds one result; returns the next action, or NONE if the rules refuse it.
static znx_radio_action_t feed(const znx_radio_event_t *ev) {
    znx_radio_action_t next = {ZNX_RADIO_ACT_NONE, 0, 0};
    if (znx_radio_event(ev, now(), probe(), &next) != ZNX_RADIO_OK) {
        R.stats.rejected++;
        next.kind = ZNX_RADIO_ACT_NONE;
        return next;
    }
    R.stats.events++;
    return next;
}

// The argument of a start action. A station start of a station switch gets the
// switch target. Any other station start is an unwind to the saved selection:
// the target was wiped when its own start ran, so the station start gets the
// "join the saved selection" target (no SSID, no key).
static const znr_target_t saved_selection = {.kind = ZNR_TARGET_STATION, .has_ssid = 0};

static const znr_target_t *start_argument(uint8_t kind) {
    if (kind == ZNX_RADIO_ACT_START_AP) {
        return &R.target;
    }
    if (kind == ZNX_RADIO_ACT_START_STATION) {
        return R.target.kind == ZNR_TARGET_STATION ? &R.target : &saved_selection;
    }
    return NULL;
}

// Carries out act and whatever the rules return next, until the rules say
// wait or stop. Only a finished chain ends a switch.
// The end of an entry or a step. A report exists only once the rules have
// finished a switch; taking it ends any wait that was left behind (an aborted
// drain leaves its scan action unanswered). Without a report nothing changes.
static void settle(void) {
    finish_switch();
}

static void carry(znx_radio_action_t act) {
    // ACT_NONE from the rules means "wait for an event or a tick". An action
    // in flight (a stop or a start) keeps waiting for its answer. A non-NONE
    // action is the rules' replacement: it runs, and it is the one awaited.
    if (act.kind == ZNX_RADIO_ACT_NONE) {
        settle();
        return;
    }
    for (unsigned n = 0; act.kind != ZNX_RADIO_ACT_NONE; ++n) {
        if (n >= R_MAX_ACTIONS || act.kind == ZNX_RADIO_ACT_REBOOT) {
            R.stats.reboots++;
            wipe_target();
            R.ports.reboot(R.ports.ctx);
            return;
        }
        R.pending = act.kind;
        R.pending_epoch = act.epoch;
        R.waiting = true;
        R.switch_open = true;
        R.stats.actions++;
        R.ports.run(R.ports.ctx, act.kind, act.epoch, act.protected, start_argument(act.kind));
        if (is_start(act.kind)) {
            wipe_target();
        }
        znx_radio_event_t ev;
        memset(&ev, 0, sizeof ev);
        if (!R.ports.poll(R.ports.ctx, act.kind, &ev) || !normalize(&ev)) {
            publish_now(ZN_STATUS_OK, false);
            return; // waits for the next step
        }
        R.waiting = false;
        act = feed(&ev);
    }
    finish_switch();
}

// ---- the service table ----------------------------------------------------------

static int svc_claim(void *ctx, uint8_t slot, uint32_t generation, int takeover, znr_grant_t *out,
    int *fresh) {
    (void)ctx;
    int rc = enter(true);
    if (rc != ZNR_OK) {
        return rc;
    }
    znx_radio_grant_t g;
    uint8_t made = 0;
    rc = znx_radio_claim(slot, generation, takeover ? 1 : 0, &g, &made);
    if (rc == ZNX_RADIO_OK) {
        from_rules(&g, out);
        *fresh = made ? 1 : 0;
    }
    leave();
    return rc;
}

static int svc_release(void *ctx, const znr_grant_t *grant) {
    (void)ctx;
    int rc = enter(true);
    if (rc != ZNR_OK) {
        return rc;
    }
    znx_radio_grant_t g;
    to_rules(grant, &g);
    znx_radio_action_t act = {ZNX_RADIO_ACT_NONE, 0, 0};
    rc = znx_radio_release(&g, now(), probe(), &act);
    if (rc == ZNX_RADIO_OK) {
        carry(act);
    }
    leave();
    return rc;
}

static int svc_switch(void *ctx, const znr_grant_t *grant, const znr_target_t *target) {
    (void)ctx;
    int rc = enter(true);
    if (rc != ZNR_OK) {
        return rc;
    }
    R.stats.switches++;
    #if ZNR_HOTSPOT_ONLY
    // Nothing to stop. The rules would still take the station down when a scan runs.
    if (target->kind == ZNR_TARGET_OFF && !transition_active()) {
        znx_radio_grant_t live;
        to_rules(grant, &live);
        rc = znx_radio_check_live(&live);
        leave();
        return rc;
    }
    #endif
    uint8_t checked = R.ports.check_target(R.ports.ctx, target) ? 1 : 0;
    uint8_t reserved = checked && R.ports.reserve(R.ports.ctx, target) ? 1 : 0;
    uint8_t protected_hotspot = (target->kind == ZNR_TARGET_HOTSPOT && target->has_key) ? 1 : 0;
    znx_radio_grant_t g;
    to_rules(grant, &g);
    znx_radio_action_t act = {ZNX_RADIO_ACT_NONE, 0, 0};
    rc = znx_radio_switch(&g, target->kind, protected_hotspot, checked, reserved, now(), probe(),
        &act);
    if (rc != ZNX_RADIO_OK) {
        // Refused: nothing changed, and the target of a running switch is kept.
        R.stats.refused++;
        leave();
        return rc;
    }
    // Only an accepted switch stages its target. Its start action reads it;
    // carry() wipes it at the start boundary, and finish_switch at the report.
    memcpy(&R.target, target, sizeof R.target);
    R.switch_open = true;
    carry(act);
    leave();
    return ZNR_OK;
}

static int svc_configure(void *ctx, const znr_grant_t *grant, const znr_config_t *config) {
    (void)ctx;
    int rc = enter(true);
    if (rc != ZNR_OK) {
        return rc;
    }
    znx_radio_grant_t g;
    to_rules(grant, &g);
    // A country change interrupts ordinary users; a power change does not.
    uint8_t disruptive = (config->fields & ZNR_CONFIG_COUNTRY) != 0 ? 1 : 0;
    rc = znx_radio_configure_check(&g, disruptive, probe());
    if (rc == ZNX_RADIO_OK) {
        rc = R.ports.configure(R.ports.ctx, config);
        if (rc == ZNX_RADIO_OK) {
            rc = znx_radio_configure_commit(&g, disruptive, probe());
        }
    }
    leave();
    return rc;
}

static int svc_clients(void *ctx, const znr_grant_t *grant, uint8_t macs[][6], uint32_t cap) {
    (void)ctx;
    int rc = enter(false);
    if (rc != ZNR_OK) {
        return rc;
    }
    znx_radio_grant_t g;
    to_rules(grant, &g);
    rc = znx_radio_check_live(&g);
    if (rc == ZNX_RADIO_OK) {
        rc = R.ports.clients(R.ports.ctx, macs, cap);
    }
    leave();
    return rc;
}

static void svc_capabilities(void *ctx, znr_caps_t *out) {
    (void)ctx;
    if (enter(false) != ZNR_OK) {
        memset(out, 0, sizeof *out);
        return;
    }
    R.ports.capabilities(R.ports.ctx, out);
    leave();
}

static int svc_holder(void *ctx, znr_grant_t *out) {
    (void)ctx;
    if (enter(false) != ZNR_OK) {
        return 0;
    }
    znx_radio_grant_t g;
    int have = znx_radio_holder(&g) == 1;
    if (have) {
        from_rules(&g, out);
    }
    leave();
    return have ? 1 : 0;
}

static void svc_owner_stopped(void *ctx, uint8_t slot, uint32_t generation) {
    (void)ctx;
    if (enter(true) != ZNR_OK) {
        return;
    }
    znx_radio_action_t act = {ZNX_RADIO_ACT_NONE, 0, 0};
    if (znx_radio_owner_stopped(slot, generation, now(), probe(), &act) == ZNX_RADIO_OK) {
        carry(act);
    }
    leave();
}

static void svc_force_stop(void *ctx, uint8_t cause) {
    (void)ctx;
    if (enter(true) != ZNR_OK) {
        return;
    }
    znx_radio_action_t act = {ZNX_RADIO_ACT_NONE, 0, 0};
    if (znx_radio_force_stop(cause, now(), probe(), &act) == ZNX_RADIO_OK) {
        carry(act);
    }
    leave();
}

// A new VM. The rules refuse an epoch they already have: then nothing changes
// and the waiting action, if any, goes on.
static void svc_reset(void *ctx) {
    (void)ctx;
    if (enter(true) != ZNR_OK) {
        return;
    }
    znx_radio_action_t act = {ZNX_RADIO_ACT_NONE, 0, 0};
    if (znx_radio_vm_reset(R.ports.vm_epoch(R.ports.ctx), now(), probe(), &act) == ZNX_RADIO_OK) {
        // The VM and its switch are gone: no staged secret survives the reset.
        wipe_target();
        carry(act);
    }
    leave();
}

static const znr_service_t service_table = {
    .claim = svc_claim,
    .release = svc_release,
    .switch_to = svc_switch,
    .configure = svc_configure,
    .clients = svc_clients,
    .capabilities = svc_capabilities,
    .holder = svc_holder,
    .owner_stopped = svc_owner_stopped,
    .force_stop = svc_force_stop,
    .reset = svc_reset,
};

// ---- public ------------------------------------------------------------------------

static bool ports_complete(const znr_radio_ports_t *p) {
    return p->lock != NULL && p->unlock != NULL && p->caller != NULL && p->now != NULL &&
        p->probe != NULL && p->vm_epoch != NULL && p->check_target != NULL &&
        p->reserve != NULL && p->run != NULL && p->poll != NULL && p->fill != NULL &&
        p->publish != NULL && p->reboot != NULL && p->configure != NULL &&
        p->clients != NULL && p->capabilities != NULL;
}

int znr_radio_service_init(const znr_radio_ports_t *ports) {
    if (R.init || ports == NULL || !ports_complete(ports)) {
        return ZNR_E_INVAL;
    }
    R.ports = *ports;
    if (znx_radio_init(R.ports.vm_epoch(R.ports.ctx)) != ZNX_RADIO_OK) {
        return ZNR_E_INVAL;
    }
    R.init = true;
    publish_now(ZN_STATUS_OK, true);
    return ZNR_OK;
}

const znr_service_t *znr_radio_service_table(void) {
    return R.init ? &service_table : NULL;
}

void znr_radio_service_step(void) {
    if (!R.init) {
        return;
    }
    // A step takes no admission (CTF12). An open switch has held it since it began,
    // and only the end of the switch gives it back. Without a switch the rules have
    // no action and no deadline, so the step has nothing to do and refuses no
    // Settings call.
    if (enter(false) != ZNR_OK) {
        return;
    }
    if (!transition_active()) {
        settle();
        leave();
        return;
    }
    if (R.waiting) {
        znx_radio_event_t ev;
        memset(&ev, 0, sizeof ev);
        if (R.ports.poll(R.ports.ctx, R.pending, &ev) && normalize(&ev)) {
            // The wait is complete: clear it before its answer is fed. The
            // answer's next action, if any, sets a new wait in carry().
            R.waiting = false;
            carry(feed(&ev));
            leave();
            return;
        }
    }
    // Deadlines run even while an action waits: the rules replace a stuck
    // action with the one that ends it.
    // A deadline can also end a switch with no action (an aborted drain); its
    // report is then taken here, so the settled snapshot is published.
    znx_radio_action_t act = {ZNX_RADIO_ACT_NONE, 0, 0};
    if (znx_radio_tick(now(), probe(), &act) == ZNX_RADIO_OK && act.kind != ZNX_RADIO_ACT_NONE) {
        carry(act);
    } else {
        settle();
    }
    leave();
}

bool znr_radio_service_quiet(void) {
    return R.init && !R.waiting && R.published && R.last.mode == ZN_LINK_MODE_OFF &&
        R.last.phase == ZN_LINK_PHASE_DOWN;
}

znr_radio_stats_t znr_radio_service_stats(void) {
    return R.stats;
}
