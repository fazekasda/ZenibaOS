// SPDX-License-Identifier: Apache-2.0
//
// Included by znet_radio.c in the N52 test build only (ZNR_TEST_HEADER).
#ifndef ZNRTEST_H
#define ZNRTEST_H
#include "net_abi.h"
void znrtest_before_object(void);
#define ZNR_BEFORE_OBJECT() znrtest_before_object()
void znrtest_tap(const zn_link_snapshot_t *snapshot, zn_status_t error);
#define ZNR_PUBLISH_TAP(snapshot, error) znrtest_tap(snapshot, error)
#endif
