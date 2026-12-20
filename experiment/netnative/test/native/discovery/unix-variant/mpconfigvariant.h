// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the N76 discovery host test. Only
// netnative-discovery-tests uses it.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

// Read back as sys.implementation._build. test_discovery.py checks it, so a
// run on another port fails.
#define MICROPY_BOARD_BUILD_NAME "zeniba-netdiscovery"

#include "../mpconfigvariant_common.h"
