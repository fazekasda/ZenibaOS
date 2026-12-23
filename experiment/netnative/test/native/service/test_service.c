// SPDX-License-Identifier: Apache-2.0
//
// N45: the native network service keeps its published interface epoch and
// sequence across a stop and start in the same VM. The production
// zeniba_net_service.c, modznet.c and the Rust station machine and C ABI
// layer are compiled unchanged; the radio and network leaves are stubs.
// Prints "case_service_restart: ok (<n> checks)" on success.
//
// K08: the same binary then drives a radio that stops answering (the adapter's
// verdict is faked here; test/station checks it) and prints
// "case_radio_recovery: ok (<n> checks)".

#include <stdio.h>
#include <string.h>

#ifndef ZNS_SERVICE_SOURCE
#define ZNS_SERVICE_SOURCE "zeniba_net_service.c"
#endif
#include ZNS_SERVICE_SOURCE

extern zn_station_observation_t fake_obs;
extern uint32_t fake_now_ms;
extern uint32_t zn_tcp_close_cuts;

static int checks;

#define CHECK(cond, msg)                                                     \
    do {                                                                     \
        checks++;                                                            \
        if (!(cond)) {                                                       \
            printf("FAIL %s\n", msg);                                        \
            return 1;                                                        \
        }                                                                    \
    } while (0)

static bool fake_silent;
static int fake_mutes, fake_power_offs, fake_joins;
static uint32_t epoch_at_mute, epoch_at_power_off;

bool zn_station_silent(zn_station_t *st) {
    (void)st;
    return fake_silent;
}

void zn_station_mute(zn_station_t *st) {
    (void)st;
    fake_mutes++;
    epoch_at_mute = S.epoch;
}

void zn_station_power_off(zn_station_t *st) {
    (void)st;
    fake_power_offs++;
    epoch_at_power_off = S.epoch;
    fake_silent = false;
    fake_obs.reading = ZN_STATION_IDLE;
}

extern uint32_t zn_station_joins;

/* Passes every 5 ms until the rules ask for a join; returns the time it took,
 * or 0 after `limit` ms. */
static uint32_t until_join(uint32_t limit) {
    uint32_t start = fake_now_ms;
    fake_joins = (int)zn_station_joins;
    while (fake_now_ms - start < limit) {
        fake_now_ms += 5;
        step();
        if ((int)zn_station_joins != fake_joins) {
            return fake_now_ms - start;
        }
    }
    return 0;
}

static int radio_recovery(void) {
    static const uint8_t ssid[] = "net";
    static const uint32_t pauses[] = {5000, 15000, 30000, 60000, 60000};
    checks = 0;
    int32_t err = 0;
    fake_obs.reading = ZN_STATION_IDLE;
    CHECK(start_service(), "start");
    CHECK(sv_configure(ssid, 3, NULL, 0, &err) == 0, "configure");
    CHECK(sv_join(30000, 0, &err) == 0, "join");
    fake_obs.reading = ZN_STATION_UP;
    step();
    CHECK(sv_link() == 2, "link up");
    uint32_t epoch = S.epoch;

    fake_silent = true;
    step();
    zn_link_snapshot_t pub;
    CHECK(fake_mutes == 1 && fake_power_offs == 1, "radio powered off once");
    CHECK(sv_link() == 4 && sv_failure() == 5, "link failed with a radio failure");
    CHECK(znb_last(&pub) && pub.phase == ZN_LINK_PHASE_FAILED, "failure published");
    CHECK(S.epoch != epoch && epoch_at_mute == epoch && epoch_at_power_off == S.epoch,
        "muted, then connections retired, then power off");
    CHECK(S.stats.radio_resets == 1, "counted");

    CHECK(until_join(pauses[0] - 100) == 0, "no rejoin before the pause");
    CHECK(until_join(200) != 0, "rejoin after the pause");

    /* The chip stays silent: each try waits longer. */
    for (int i = 1; i < 5; i++) {
        fake_silent = true;
        step();
        uint32_t took = until_join(70000);
        CHECK(took >= pauses[i] - 100 && took <= pauses[i] + 100, "backoff between tries");
    }
    fake_obs.reading = ZN_STATION_UP;
    step();
    CHECK(sv_link() == 2, "link up again");

    /* A shutdown with a silent radio finishes and leaves the power alone. */
    int offs = fake_power_offs;
    fake_silent = true;
    stop_service();
    CHECK(!zns_running() && fake_power_offs == offs, "shutdown does not recover");
    fake_silent = false;
    printf("case_radio_recovery: ok (%d checks)\n", checks);
    return 0;
}

int main(void) {
    fake_obs.reading = ZN_STATION_IDLE;
    fake_obs.refused = false;
    znb_reset();

    CHECK(start_service(), "first start");
    CHECK(zns_running(), "first service is running");
    step();
    zn_link_snapshot_t before;
    CHECK(znb_last(&before), "first observation published");
    uint32_t before_epoch = before.interface_epoch;
    uint32_t before_sequence = before.sequence;

    stop_service();
    CHECK(!zns_running(), "service stopped");
    CHECK(zn_tcp_close_cuts == 1, "stop cuts the closed connections");

    /* A new service in the same VM, without znb_reset(). */
    CHECK(start_service(), "restart");
    CHECK(zns_running(), "restarted service is running");
    step();
    zn_link_snapshot_t after;
    CHECK(znb_last(&after), "observation after restart published");
    printf("restart: epoch %u -> %u, sequence %u -> %u\n", before_epoch,
        after.interface_epoch, before_sequence, after.sequence);
    CHECK(after.interface_epoch > before_epoch,
        "epoch strictly newer after restart");
    CHECK(after.sequence > before_sequence,
        "sequence strictly newer after restart");

    stop_service();
    printf("case_service_restart: ok (%d checks)\n", checks);
    return radio_recovery();
}
