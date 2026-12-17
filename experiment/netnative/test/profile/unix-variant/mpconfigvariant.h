// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the profile storage adapter tests (N18). Only
// netnative-profile-tests uses it, with and without the S06 FAT patch.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

// Read back as sys.implementation._build; the fixture checks it.
#define MICROPY_BOARD_BUILD_NAME "zeniba-netprofile"

#include "../mpconfigvariant_common.h"
