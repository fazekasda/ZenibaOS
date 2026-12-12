# SPDX-License-Identifier: Apache-2.0
#
# MicroPython user C module `_zeniba_net` for the ZenibaOS network service:
# non-blocking lwIP DNS (task P07) and the non-blocking CYW43 Wi-Fi scan
# (task SET05). Include it from a board's USER_C_MODULES file after the
# P04 runtime adapter. It only adds sources and wraps nothing.

add_library(usermod_zeniba_net INTERFACE)
target_sources(usermod_zeniba_net INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/modzeniba_net.c
    ${CMAKE_CURRENT_LIST_DIR}/zeniba_dns.c
    ${CMAKE_CURRENT_LIST_DIR}/zeniba_scan.c
)
target_include_directories(usermod_zeniba_net INTERFACE ${CMAKE_CURRENT_LIST_DIR})
target_link_libraries(usermod INTERFACE usermod_zeniba_net)
