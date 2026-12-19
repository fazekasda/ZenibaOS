// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the N61 example app host test. Only
// netnative-examples-tests uses it.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

// Read back as sys.implementation._build. test_examples.py checks it, so a run
// on another port fails.
#define MICROPY_BOARD_BUILD_NAME "zeniba-netexamples"

#include "../mpconfigvariant_common.h"

// Every import is routed through the ZenibaOS loader, as on the badge.
#define mp_builtin___import__ zeniba_import
