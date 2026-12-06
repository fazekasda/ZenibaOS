// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the host loader test (host_loader). The standard
// feature level, with every import routed through the ZenibaOS loader the
// same way the badge's board header routes it.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

#include "../mpconfigvariant_common.h"

#define mp_builtin___import__ zeniba_import
