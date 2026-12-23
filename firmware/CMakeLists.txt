cmake_minimum_required(VERSION 3.20)
set(PICO_BOARD zeniba_tufty2350)
set(PICO_HARD_FLOAT_ABI ON CACHE BOOL "Match the Rust eabihf target")
set(PICO_BOARD_HEADER_DIRS "${CMAKE_CURRENT_LIST_DIR}/boards")
include("$ENV{PICO_SDK_PATH}/external/pico_sdk_import.cmake")

project(zenibaos C CXX ASM)
pico_sdk_init()

set(rust_target thumbv8m.main-none-eabihf)
set(cargo_out "${CMAKE_CURRENT_BINARY_DIR}/cargo")
set(rust_archive "${cargo_out}/${rust_target}/release/libzenibaos.a")
add_custom_target(rust_firmware
    BYPRODUCTS "${rust_archive}"
    COMMAND cargo build --frozen --release --target "${rust_target}"
            --target-dir "${cargo_out}"
    WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
    VERBATIM
)

add_executable(zenibaos board.c runtime/zeniba_panic.c)
add_dependencies(zenibaos rust_firmware)
target_link_libraries(zenibaos PRIVATE "${rust_archive}" pico_stdlib hardware_watchdog)
pico_set_program_name(zenibaos "ZenibaOS")
pico_add_extra_outputs(zenibaos)

install(TARGETS zenibaos DESTINATION .)
install(FILES "${CMAKE_CURRENT_BINARY_DIR}/zenibaos.uf2" DESTINATION .)
