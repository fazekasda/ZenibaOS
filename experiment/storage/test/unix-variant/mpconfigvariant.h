// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the S02 storage fixtures (boot_mount.py,
// settings_save.py): standard features with the VFS, littlefs v2 and FAT
// drivers of the pinned tree.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

#include "../mpconfigvariant_common.h"
