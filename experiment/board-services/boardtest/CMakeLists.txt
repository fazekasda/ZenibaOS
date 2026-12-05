# SPDX-License-Identifier: Apache-2.0
#
# Board-services bench image. Built against the reference build's patched
# Pico SDK, vendor board header and toolchain, so the drivers are exercised in
# the configuration the MicroPython experiment image uses (250 MHz, soft-float
# calling convention, RP2350B). The Nix package passes every path below.
cmake_minimum_required(VERSION 3.20)

foreach(var PICO_SDK_PATH ZENIBA_TUFTY2350_DIR PIMORONI_PICO_PATH)
    if(NOT DEFINED ${var})
        message(FATAL_ERROR "set ${var}")
    endif()
endforeach()

set(PICO_PLATFORM rp2350)
set(PICO_BOARD pimoroni_tufty2350)
set(PICO_BOARD_HEADER_DIRS ${ZENIBA_TUFTY2350_DIR}/board)
include(${PICO_SDK_PATH}/external/pico_sdk_import.cmake)

project(zenibaos_boardtest C CXX ASM)
set(CMAKE_C_STANDARD 11)
set(CMAKE_CXX_STANDARD 17)
pico_sdk_init()

include(${CMAKE_CURRENT_LIST_DIR}/../board_services.cmake)

add_executable(zenibaos-boardtest main.c)
target_compile_options(zenibaos-boardtest PRIVATE -Wall -Wextra -Werror)
if(DEFINED ZENIBA_BOARDTEST_VERSION)
    target_compile_definitions(zenibaos-boardtest PRIVATE
        ZENIBA_BOARDTEST_VERSION="${ZENIBA_BOARDTEST_VERSION}")
endif()
target_link_libraries(zenibaos-boardtest PRIVATE zeniba_board_services pico_stdlib)
pico_enable_stdio_usb(zenibaos-boardtest 1)
pico_enable_stdio_uart(zenibaos-boardtest 0)
pico_set_program_name(zenibaos-boardtest "ZenibaOS board services test")
pico_add_extra_outputs(zenibaos-boardtest)

install(FILES
    ${CMAKE_CURRENT_BINARY_DIR}/zenibaos-boardtest.elf
    ${CMAKE_CURRENT_BINARY_DIR}/zenibaos-boardtest.elf.map
    ${CMAKE_CURRENT_BINARY_DIR}/zenibaos-boardtest.dis
    ${CMAKE_CURRENT_BINARY_DIR}/zenibaos-boardtest.uf2
    DESTINATION .)
