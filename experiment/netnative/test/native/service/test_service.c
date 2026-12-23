// SPDX-License-Identifier: Apache-2.0
//
// N45: the native network service keeps its published interface epoch and
// sequence across a stop and start in the same VM. The production
// zeniba_net_service.c, modznet.c and the Rust station machine and C ABI
// layer are compiled unchanged; the radio and network leaves are stubs.
// Prints "case_service_restart: ok (<n> checks)" on success.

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
    return 0;
}
