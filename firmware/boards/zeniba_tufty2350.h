// SPDX-License-Identifier: Apache-2.0
#pragma once

// Tufty 2350 uses the 48-GPIO RP2350B and 16 MiB flash.
pico_board_cmake_set(PICO_PLATFORM, rp2350)
#define PICO_RP2350A 0
#define PICO_BOOT_STAGE2_CHOOSE_W25Q080 1
pico_board_cmake_set_default(PICO_FLASH_SIZE_BYTES, 0x1000000)
#define PICO_FLASH_SIZE_BYTES 0x1000000
#define ZENIBA_REAR_LED_PIN 0
