// SPDX-License-Identifier: Apache-2.0
//
// The `znet` base module and its bounded event batch (task N14).
//
// Guest side (modznet.c), from either slot, in start() or any callback:
//
//   znet.watch(callback) -> handle
//       Registers the instance's one watch. callback(ctx, handle) runs on
//       the instance's own dispatcher, like any _zeniba operation. It may be
//       called before the network service exists. The first notification
//       carries a link snapshot once the service has published one.
//   znet.events(handle, limit=8) -> list of (source, kind, value, error)
//       Takes at most `limit` records, 1 to EVENTS_MAX. The take is the
//       acknowledgement; whatever is left signals the watch again. A batch
//       may be empty. Every record is a new tuple of small ints: nothing in
//       it refers to C storage.
//   znet.unwatch() -> bool
//
// Records:
//   (SOURCE_LINK, KIND_INITIAL or KIND_CHANGE,
//    (mode, phase, cause, interface_epoch, sequence), error)
//       The latest published link state. Changes that arrive before the
//       owner takes merge into one record. error is 0 or a ZN_STATUS_* code
//       the service published, for example IO with phase FAILED when it
//       failed to start. KIND_INITIAL is the first record a watch takes
//       after watch(); later ones are KIND_CHANGE.
//   (SOURCE_RESOURCE, KIND_READY, (index, sequence, bits), 0)
//       Readiness bits of one of the owner's resources (zno_take).
//
// Core 0 side (the service, N45 onwards):
//   znb_publish(snapshot, error) stores a copy and signals every live watch.
//   No allocation, no guest code, only the zno_port_lock() critical section
//   and zo_signal(). Either core may call it.
//
// With the radio binding built in (ZNET_WITH_RADIO), znr_publish_link() in
// znet_radio.h is the only caller of znb_publish(); see there.
//
// Caller duties of the runtime: call znb_reset() wherever zno_reset() runs.
// Before that, a published state of an earlier VM would be delivered again.
//
// Order inside watch(): zno_reserve_watch(), build the handle int, root the
// callback, then zno_watch(). If building the int raises, the reservation is
// undone (zno_unwatch, zo_close, root cleared) before the exception
// propagates. events() takes into stack storage and builds the records
// afterwards; if building raises, the taken snapshot is marked unseen and
// the taken bits are reported again with zno_ready(), so nothing is lost.

#ifndef ZENIBA_MODZNET_H
#define ZENIBA_MODZNET_H

#include <stdbool.h>
#include <stdint.h>

#include "net_abi.h"

#define ZNB_EVENTS_MAX 8u
#define ZNB_EVENTS_DEFAULT 8u

#define ZNB_SOURCE_LINK 0
#define ZNB_SOURCE_RESOURCE 1

#define ZNB_KIND_INITIAL 0
#define ZNB_KIND_CHANGE 1
#define ZNB_KIND_READY 2

typedef struct {
    uint32_t publishes;  // znb_publish() calls
    uint32_t signals;    // zo_signal() calls made by publish or watch
    uint32_t snapshots;  // link records taken
    uint32_t restored;   // takes undone because building the batch raised
} znb_stats_t;

// Forgets the published state and every owner record.
void znb_reset(void);

// Publishes the link state; `error` is ZN_STATUS_OK or a failure.
void znb_publish(const zn_link_snapshot_t *snapshot, zn_status_t error);

// Copies the last published snapshot; false while nothing is published. A
// restarted service continues its epoch and sequence from it (N45).
bool znb_last(zn_link_snapshot_t *out);

znb_stats_t znb_stats(void);

#endif // ZENIBA_MODZNET_H
