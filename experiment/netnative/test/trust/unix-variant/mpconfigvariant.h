// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the trust anchor reader tests (N34). Only
// netnative-trust-tests uses it.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

// Read back as sys.implementation._build; the fixture checks it.
#define MICROPY_BOARD_BUILD_NAME "zeniba-nettrust"

#include "../mpconfigvariant_common.h"
