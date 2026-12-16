// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the native networking host tests (N05). Only
// netnative-host-tests uses it, so later rows may change it without
// touching the ports the V1 checks share.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

// Read back as sys.implementation._build. smoke.py checks it, so a run on
// another port fails.
#define MICROPY_BOARD_BUILD_NAME "zeniba-netnative"

#include "../mpconfigvariant_common.h"
