// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the N45 production service host test. Only
// netnative-service-host-tests uses it.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

// Read back as sys.implementation._build. test_service_host.py checks it, so
// a run on another port fails.
#define MICROPY_BOARD_BUILD_NAME "zeniba-netsvc"

// Deterministic clock. zeniba_net_service.c reads both directly and the
// fixed UTC date puts the N36 test certificates in their validity window.
// The definitions are in usermod/nsvctest.c.
#include <stdint.h>
uint32_t znsvctest_ticks_ms(void);
uint64_t znsvctest_time_ns(void);
#define mp_hal_ticks_ms znsvctest_ticks_ms
#define mp_hal_time_ns znsvctest_time_ns

#include "../mpconfigvariant_common.h"
