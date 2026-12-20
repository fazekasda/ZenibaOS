// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the N80 lifecycle host test. Only netnative-lifecycle-tests
// uses it, so later rows may change it without touching the ports the V1
// checks share.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

// Read back as sys.implementation._build. test_lifecycle.py checks it, so a
// run on another port fails.
#define MICROPY_BOARD_BUILD_NAME "zeniba-netlifecycle"

#include "../mpconfigvariant_common.h"
