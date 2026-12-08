// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the S04 package fixtures: the pinned tree's VFS,
// littlefs and FAT drivers (as the S02/S03 fixtures use them) with every
// import routed through the ZenibaOS loader, as the badge routes it.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

#include "../mpconfigvariant_common.h"

#define mp_builtin___import__ zeniba_import
