// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the CTF11 HTTP transport test. Only
// netnative-http-transport-tests uses it: the production service of the CTF
// image with the HTTP server and its lwIP transport.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

// Read back as sys.implementation._build. test_http_transport.py checks it.
#define MICROPY_BOARD_BUILD_NAME "zeniba-nethttplwip"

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
