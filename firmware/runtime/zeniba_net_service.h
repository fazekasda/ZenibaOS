// SPDX-License-Identifier: Apache-2.0
//
// The native network service of the experimental image (plan row N45). It is
// the one place that links the leaves of firmware/net and the Rust rules of
// firmware/src/net/ffi into one service and binds them to the runtime tables
// that exist already: zwn_service_t (N43), znlg_service_t (N41), the resolver
// flush (N23), znb_publish (N14b), the handover (N44) and the stop hooks
// (N13).
//
// The module `zeniba_netsvc` is what the shell sees in place of the V1
// zeniba_net.Service:
//
//   zeniba_netsvc.start(z) -> Service    create and start the service
//   zeniba_netsvc.attach_volume(fs)      the volume owner mounted /system
//   zeniba_netsvc.detach_volume()        ... and is about to unmount it
//   zeniba_netsvc.LINK_NAMES             ("off", "joining", "up", "lost", "failed")
//   zeniba_netsvc.shutdown_hang()        None, or (caller, step, earlier) when a
//                                        network shutdown hung and the watchdog
//                                        cover rebooted the badge before this
//                                        boot (zeniba_net_cover.h)
//   Service.poll() / shutdown() / instance_stopped(slot, generation)
//   Service.link / power_save            attributes
//   Service.time_wait_ms() / query_time(host, port)   the zeniba_wifi ones
//
// Threads. The service runs on core 0: poll(), start(), shutdown() and the
// network steps. The facade of the apps (znlg) runs on core 1 and reaches the
// Rust transfer table, which has its own lock. Core 0 and core 1 never wait
// for each other for longer than one table call.
//
// Shutdowns. Service.shutdown() and zns_vm_end() hold the watchdog cover
// (zeniba_net_cover.h) while they stop the service, and the soft reset holds
// it around all of its network stops; a stop that does not return reboots
// the badge. The first zns_vm_start() of a boot prints one line when the
// previous boot ended that way.
//
// Caller duties of the runtime (the n45 runtime patch):
//  - zns_vm_start() once the VM is ready, before any script runs.
//  - zns_vm_end() at the start of a soft reset, after core 1 stopped, inside
//    the soft reset's cover (runtime-shutdown-cover.patch).
//  - znlg_owner_stopped(slot, generation) wherever an instance's resources
//    are stopped (zeniba_sv_stop and launch teardown).
//  - zeniba_runtime.c calls znb_reset() beside znl_reset().

#ifndef ZENIBA_NET_SERVICE_H
#define ZENIBA_NET_SERVICE_H

#include <stdbool.h>
#include <stdint.h>

void zns_vm_start(void);
void zns_vm_end(void);

// Whether the service is running (start() ran and shutdown() has not).
bool zns_running(void);

// Counters for the host and hardware tests.
typedef struct {
    uint32_t steps;
    uint32_t starts;
    uint32_t shutdowns;
    uint32_t reconfigs;
    uint32_t epoch_changes;
    uint32_t publishes;
    uint32_t radio_resets; // K08: a silent radio was powered off
} zns_stats_t;
zns_stats_t zns_stats(void);

#endif // ZENIBA_NET_SERVICE_H
