# SPDX-License-Identifier: Apache-2.0
#
# Tufty 2350 board services as a Pico SDK INTERFACE library.
#
# Include this file after pico_sdk_init() (or, inside the MicroPython rp2 port,
# from a user C module) and link `zeniba_board_services`. It needs two pinned
# vendor trees, both available from the reference build:
#
#   ZENIBA_TUFTY2350_DIR  pimoroni/tufty2350 at v3.1.1, for st7789_parallel.pio
#   PIMORONI_PICO_PATH    pimoroni/pimoroni-pico, for pimoroni_i2c and pcf85063a
#
# The vendor `st7789` user module drives the same pins, PIO block and panel.
# Remove it from a build that links this library.

if(NOT DEFINED ZENIBA_TUFTY2350_DIR)
    message(FATAL_ERROR "zeniba_board_services: set ZENIBA_TUFTY2350_DIR to the pinned tufty2350 source")
endif()
if(NOT DEFINED PIMORONI_PICO_PATH)
    message(FATAL_ERROR "zeniba_board_services: set PIMORONI_PICO_PATH to the pinned pimoroni-pico source")
endif()

# The MicroPython build already defines these targets through its user modules.
if(NOT TARGET pimoroni_i2c)
    include(${PIMORONI_PICO_PATH}/common/pimoroni_i2c.cmake)
endif()
if(NOT TARGET pcf85063a)
    include(${PIMORONI_PICO_PATH}/drivers/pcf85063a/pcf85063a.cmake)
endif()

set(_zb_dir ${CMAKE_CURRENT_LIST_DIR})
add_library(zeniba_board_services INTERFACE)
target_sources(zeniba_board_services INTERFACE
    ${_zb_dir}/src/buttons.c
    ${_zb_dir}/src/clockface.c
    ${_zb_dir}/src/diag.c
    ${_zb_dir}/src/display.c
    ${_zb_dir}/src/frame.c
    ${_zb_dir}/src/input.c
    ${_zb_dir}/src/power.c
    ${_zb_dir}/src/power_calc.c
    ${_zb_dir}/src/rtc.cpp
    ${_zb_dir}/src/rtc_io.c
    ${_zb_dir}/src/stack.c
    ${_zb_dir}/src/time.c
)
target_include_directories(zeniba_board_services INTERFACE
    ${_zb_dir}/include
    ${PIMORONI_PICO_PATH}
)
pico_generate_pio_header(zeniba_board_services
    ${ZENIBA_TUFTY2350_DIR}/modules/c/st7789/st7789_parallel.pio)
target_link_libraries(zeniba_board_services INTERFACE
    pico_aon_timer
    pico_stdlib
    hardware_adc
    hardware_dma
    hardware_i2c
    hardware_irq
    hardware_pio
    hardware_psram
    hardware_pwm
    hardware_vreg
    pimoroni_i2c
    pcf85063a
)
unset(_zb_dir)
