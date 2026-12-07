# SPDX-License-Identifier: Apache-2.0
#
# MicroPython user C module: the ZenibaOS flash service (task S02) and its
# read-only binding `_zeniba_flash`. Include it from the board's
# USER_C_MODULES file. The board must set MICROPY_HW_FLASH_STORAGE_BYTES,
# MICROPY_HW_FLASH_STORAGE_BASE and MICROPY_HW_ROMFS_BYTES to the values in
# zeniba_layout.h; zeniba_flash_rp2.c and zeniba_layout.ld check them.
#
# experiment/storage/default.nix shows the rest of the integration: the
# rp2_flash.c and msc_disk.c patch that routes the port's block devices
# through the service, and the SDK change that keeps the lockout victim in
# RAM.

add_library(usermod_zeniba_flash INTERFACE)
target_sources(usermod_zeniba_flash INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/zeniba_flash.c
    ${CMAKE_CURRENT_LIST_DIR}/zeniba_flash_rp2.c
    ${CMAKE_CURRENT_LIST_DIR}/zeniba_blockdev.c
    ${CMAKE_CURRENT_LIST_DIR}/modzeniba_flash.c
)
target_include_directories(usermod_zeniba_flash INTERFACE ${CMAKE_CURRENT_LIST_DIR})
# zeniba_flash.c places its masked section in SRAM only on the device.
target_compile_definitions(usermod_zeniba_flash INTERFACE ZF_DEVICE=1)
target_link_libraries(usermod INTERFACE usermod_zeniba_flash)

# Every call to the SDK erase and program from another object file reaches
# the service's __wrap_* version, which routes it through the service. The
# service itself calls the originals as __real_*. zeniba_layout.ld adds the
# partition assertions to the SDK linker script.
target_link_options(usermod_zeniba_flash INTERFACE
    "LINKER:--wrap=flash_range_erase"
    "LINKER:--wrap=flash_range_program"
    "LINKER:${CMAKE_CURRENT_LIST_DIR}/zeniba_layout.ld"
)
