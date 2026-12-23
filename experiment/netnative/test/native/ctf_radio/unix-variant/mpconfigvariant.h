// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the CTF12 access point test: that of the CTF11 HTTP
// transport test, without the shell's loader. Only netnative-ctf-radio-tests
// uses it.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

// Read back as sys.implementation._build. test_ctf_radio.py checks it.
#define MICROPY_BOARD_BUILD_NAME "zeniba-netctfradio"

// Deterministic clock (service_host/usermod/nsvctest.c).
#include <stdint.h>
uint32_t znsvctest_ticks_ms(void);
uint64_t znsvctest_time_ns(void);
#define mp_hal_ticks_ms znsvctest_ticks_ms
#define mp_hal_time_ns znsvctest_time_ns

#include "../mpconfigvariant_common.h"
