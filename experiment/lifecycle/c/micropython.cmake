# SPDX-License-Identifier: Apache-2.0
#
# MicroPython user C module `_zeniba_board` (task P08): the P02 board
# services (experiment/board-services) linked into the threaded runtime image
# with a Python binding. Include it from the board's USER_C_MODULES file
# after the vendor modules and after removing the vendor `st7789` module,
# which drives the same pins, PIO block and DMA.
#
# Needs:
#   ZENIBA_BOARD_SERVICES_DIR  experiment/board-services
#   ZENIBA_TUFTY2350_DIR       pinned tufty2350 tree, for st7789_parallel.pio
#   PIMORONI_PICO_PATH         pinned pimoroni-pico tree (the vendor build
#                              sets it), for the I2C and PCF85063A headers
#
# Only the binding is a user-module source. MicroPython preprocesses every
# user-module source for its qstr scan before anything else is built, and
# display.c includes the header pioasm generates, so the driver sources are
# attached to the firmware target itself once the port has created it. Their
# compile then waits for the generated header.
#
# The vendor `pimoroni_i2c` and `pcf85063a` user modules already compile
# pimoroni_i2c.cpp and pcf85063a.cpp into the image, so this file adds only
# the board-services sources. It does not use board_services.cmake, whose
# INTERFACE libraries would add the two vendor sources a second time.

foreach(var ZENIBA_BOARD_SERVICES_DIR ZENIBA_TUFTY2350_DIR PIMORONI_PICO_PATH)
    if(NOT DEFINED ${var})
        message(FATAL_ERROR "_zeniba_board: set ${var}")
    endif()
endforeach()
if(TARGET st7789)
    message(FATAL_ERROR "_zeniba_board: remove the vendor st7789 module first")
endif()

set(ZENIBA_BOARD_INCLUDES
    ${ZENIBA_BOARD_SERVICES_DIR}/include
    ${PIMORONI_PICO_PATH}
    ${PIMORONI_PICO_PATH}/drivers/pcf85063a
)

add_library(usermod_zeniba_board INTERFACE)
target_sources(usermod_zeniba_board INTERFACE ${CMAKE_CURRENT_LIST_DIR}/modzeniba_board.c)
target_include_directories(usermod_zeniba_board INTERFACE ${ZENIBA_BOARD_INCLUDES})
target_link_libraries(usermod INTERFACE usermod_zeniba_board)

function(zeniba_board_attach)
    set(zb ${ZENIBA_BOARD_SERVICES_DIR})
    target_sources(${MICROPY_TARGET} PRIVATE
        ${zb}/src/buttons.c
        ${zb}/src/clockface.c
        ${zb}/src/diag.c
        ${zb}/src/display.c
        ${zb}/src/frame.c
        ${zb}/src/input.c
        ${zb}/src/power.c
        ${zb}/src/power_calc.c
        ${zb}/src/rtc.cpp
        ${zb}/src/rtc_io.c
        ${zb}/src/stack.c
        ${zb}/src/time.c
    )
    target_include_directories(${MICROPY_TARGET} PRIVATE ${ZENIBA_BOARD_INCLUDES})
    pico_generate_pio_header(${MICROPY_TARGET}
        ${ZENIBA_TUFTY2350_DIR}/modules/c/st7789/st7789_parallel.pio
        OUTPUT_DIR ${CMAKE_BINARY_DIR}/zeniba_board)
    target_link_libraries(${MICROPY_TARGET}
        hardware_adc
        hardware_dma
        hardware_i2c
        hardware_irq
        hardware_pio
        hardware_psram
        hardware_pwm
        hardware_vreg
        pico_aon_timer
    )
endfunction()
cmake_language(DEFER CALL zeniba_board_attach)
