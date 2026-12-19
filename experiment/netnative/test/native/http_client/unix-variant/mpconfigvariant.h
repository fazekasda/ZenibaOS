// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the N64 HTTP client host test. Only
// netnative-http-client-tests uses it.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

// Read back as sys.implementation._build. test_http_client.py checks it, so
// a run on another port fails.
#define MICROPY_BOARD_BUILD_NAME "zeniba-nethttp"

// Deterministic clock shared with the fixture and the client binding.
#include <stdint.h>
uint32_t zhtest_ticks_ms(void);
uint64_t zhtest_time_ns(void);
#define mp_hal_ticks_ms zhtest_ticks_ms
#define mp_hal_time_ns zhtest_time_ns

#include "../mpconfigvariant_common.h"
