// SPDX-License-Identifier: Apache-2.0
//
// Unix port variant for the S06 saved network configuration fixtures: the
// S02/S03 storage variant (VFS, littlefs v2, FAT) plus sockets, select and
// the pinned tree's mbedTLS, so the P07 device port runs real TLS against
// the P06 fixture while the Wi-Fi file lives on the pinned FAT driver.

#define MICROPY_CONFIG_ROM_LEVEL (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)

#include "../mpconfigvariant_common.h"
