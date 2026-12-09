// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the U01 shell fixtures: the S04 package variant
// (the pinned VFS, littlefs and FAT drivers with every import routed
// through the ZenibaOS loader) plus the Rust supervisor (_zsv) and the
// badge's _zeniba_disk with its hardware hooks simulated.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

#include "../mpconfigvariant_common.h"

#define mp_builtin___import__ zeniba_import
