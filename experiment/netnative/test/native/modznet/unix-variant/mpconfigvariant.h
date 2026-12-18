// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the N14 znet host test. Only netnative-modznet-tests
// uses it, so later rows may change it without touching the ports the V1
// checks share.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

// Read back as sys.implementation._build. test_modznet.py checks it, so a
// run on another port fails.
#define MICROPY_BOARD_BUILD_NAME "zeniba-netznet"

#include "../mpconfigvariant_common.h"
