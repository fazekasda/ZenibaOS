# SPDX-License-Identifier: Apache-2.0
#
# MicroPython user C module: exclusive USB disk mode (task S05) and its
# binding `_zeniba_disk`. Include it from the board's USER_C_MODULES file
# after firmware/storage/micropython.cmake: the MSC callbacks use the S02
# flash service and block rules.
#
# experiment/usbdisk/default.nix shows the rest of the integration: msc_disk.c
# replaces the port's file, rp2.Flash and rp2.enable_msc() consult
# zeniba_disk.c (c/rp2-usb-disk.patch), and TinyUSB checks a whole
# READ10/WRITE10 range before its data stage (c/tinyusb-msc-range.patch).

add_library(usermod_zeniba_disk INTERFACE)
target_sources(usermod_zeniba_disk INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/zeniba_disk.c
    ${CMAKE_CURRENT_LIST_DIR}/modzeniba_disk.c
)
target_include_directories(usermod_zeniba_disk INTERFACE ${CMAKE_CURRENT_LIST_DIR})
target_compile_definitions(usermod_zeniba_disk INTERFACE ZD_DEVICE=1)
target_link_libraries(usermod INTERFACE usermod_zeniba_disk)
