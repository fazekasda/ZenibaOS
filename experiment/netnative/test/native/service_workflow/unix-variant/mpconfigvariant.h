// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the N45 production-service workflow check. Only
// netnative-service-workflow uses it: the shell, the loader and the real
// Rust supervisor run together with the production zeniba_netsvc service.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

// Read back as sys.implementation._build. test_service_workflow.py checks it.
#define MICROPY_BOARD_BUILD_NAME "zeniba-netsvcwf"

// Deterministic clock. zeniba_net_service.c reads both directly and the
// fixed UTC date puts the N36 test certificates in their validity window.
// The definitions are in usermod/nsvctest.c.
#include <stdint.h>
uint32_t znsvctest_ticks_ms(void);
uint64_t znsvctest_time_ns(void);
#define mp_hal_ticks_ms znsvctest_ticks_ms
#define mp_hal_time_ns znsvctest_time_ns

#include "../mpconfigvariant_common.h"

// Every import of the shell's modules goes through zeniba_loader.c, as on
// the badge, so packages can only see their own cache and the built-ins.
#define mp_builtin___import__ zeniba_import
